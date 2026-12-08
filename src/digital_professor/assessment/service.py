"""One-question-at-a-time, note-grounded assessment coordination."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import datetime, timezone
import hashlib
import logging
import re
from threading import Lock
from typing import Any, Protocol
from uuid import uuid4

from digital_professor.course_context.ingestion import CourseWorkspace
from digital_professor.interaction import InMemoryArtifactStore, StudentEvidencePipeline
from digital_professor.interaction.models import StudentEvidence, TypedSubmissionInput
from digital_professor.retrieval.index import CourseRetrievalIndex, RetrievedPassage

from .coverage import CoverageTarget, LocalCoverageChecker, has_explanation
from .semantic import LocalRubricGrader, SemanticCheckError
from .models import (
    AdditionalCoverage,
    AssessmentEngineHandoff,
    AssessmentEvaluation,
    AssessmentQuestion,
    AssessmentSessionState,
    DifficultyDecision,
    QuestionRating,
)
from .ports import AssessmentTutoringEnginePort
from .mastery import QUIZ_QUESTION_LIMIT, evidence_status, final_quiz_score, is_provisionally_mastered
from .question_bank import (
    QUESTION_TYPES as BANK_QUESTION_TYPES,
    QuestionBankGenerationError,
    QuestionGenerationProvider,
    build_question_bank,
    course_source_version,
)
from .store import QuestionNotPending, SQLiteAssessmentStore


QUESTION_TYPES = {"multiple_choice", "true_false", "open_ended"}
RATINGS = {"too_easy", "just_right", "too_hard"}
NOTE_TYPES = frozenset({"lecture_notes"})
MAX_QUESTIONS_PER_CONCEPT = 3
MAX_QUESTIONS_PER_ASSESSMENT = QUIZ_QUESTION_LIMIT
REPEAT_DEMO_QUESTION_LIMIT = 20
MAX_ATTEMPTS_PER_QUESTION = 3
RETRY_SCORE_THRESHOLD = 0.8
MAX_PENDING_COVERAGE = 20
_log = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid4()}"


class TraceStore(Protocol):
    def write(self, session_id: str, event: dict[str, Any]) -> Any: ...


class AssessmentError(ValueError):
    """Structured assessment failure with an API-safe code."""

    def __init__(self, code: str, message: str, *, status_code: int = 422) -> None:
        self.code = code
        self.status_code = status_code
        super().__init__(message)


class AssessmentService:
    """Coordinate assessment without taking over Interaction or Retrieval ownership."""

    def __init__(
        self,
        courses: dict[str, CourseWorkspace],
        indexes: dict[str, CourseRetrievalIndex],
        trace_store: TraceStore,
        *,
        tutoring_engine_port: AssessmentTutoringEnginePort | None = None,
        question_generation_provider: QuestionGenerationProvider | None = None,
        assessment_store: SQLiteAssessmentStore | None = None,
        coverage_checker: LocalCoverageChecker | None = None,
        rubric_grader: LocalRubricGrader | None = None,
        clock: Callable[[], str] = _now,
        id_factory: Callable[[str], str] = _new_id,
    ) -> None:
        self.courses = courses
        self.indexes = indexes
        self.trace_store = trace_store
        self.tutoring_engine_port = tutoring_engine_port
        self.question_generation_provider = question_generation_provider
        self.assessment_store = assessment_store
        self.coverage_checker = coverage_checker
        self.rubric_grader = rubric_grader
        self._clock = clock
        self._id = id_factory
        self.sessions: dict[str, AssessmentSessionState] = {}
        self._evidence_pipeline = StudentEvidencePipeline(InMemoryArtifactStore())
        self._bank_lock = Lock()
        self._bank_jobs: dict[tuple[str, str], int] = {}
        self._coverage_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="quiz-coverage")
        self._coverage_lock = Lock()
        self._coverage_pending: dict[str, tuple[str, str, str]] = {}
        self._coverage_notices: dict[tuple[str, str, str], str] = {}

    def close(self) -> None:
        self._coverage_worker.shutdown(wait=True)

    def prepare_question_bank(
        self, course_id: str, *, schedule: Callable[[Callable[[], None]], None] | None = None
    ) -> dict[str, Any]:
        course = self.courses.get(course_id)
        if course is None:
            raise AssessmentError("course_not_found", f"Published course not found: {course_id}", status_code=404)
        version = course_source_version(course)
        key = (course_id, version)
        with self._bank_lock:
            status = self._bank_status(course, version)
            if status["status"] not in {"not_generated", "failed"}:
                return status
            provider = self.question_generation_provider
            store = self.assessment_store
            if store is None:
                return
            self._bank_jobs[key] = status["completed_concepts"]
            pending = self._bank_status(course, version)

        def progress(completed: int) -> None:
            with self._bank_lock:
                self._bank_jobs[key] = completed

        def generate() -> None:
            try:
                try:
                    bank = build_question_bank(
                        course, CourseRetrievalIndex(course), provider, on_progress=progress, checkpoint_store=store
                    )
                except QuestionBankGenerationError as error:
                    failure = str(error)
                except Exception:
                    _log.exception("Assessment question-bank generation failed for course %s", course_id)
                    failure = "Question-bank generation failed. Verify the configured provider and retry."
                else:
                    store.save_question_bank(
                        course_id=course_id, source_version=version, bank=bank,
                        status="ready_with_gaps" if bank["unsupported_concepts"] else "ready",
                        generated_at=bank["generated_at"],
                    )
                    return
                store.save_question_bank(
                    course_id=course_id, source_version=version, status="failed",
                    generated_at=self._clock(), error_message=failure,
                )
            finally:
                with self._bank_lock:
                    del self._bank_jobs[key]

        if schedule is not None:
            schedule(generate)
            return pending
        generate()
        with self._bank_lock:
            return self._bank_status(course, version)

    def question_bank_status(self, course_id: str) -> dict[str, Any]:
        course = self.courses.get(course_id)
        if course is None:
            raise AssessmentError("course_not_found", f"Published course not found: {course_id}", status_code=404)
        with self._bank_lock:
            return self._bank_status(course, course_source_version(course))

    def _bank_status(self, course: CourseWorkspace, version: str) -> dict[str, Any]:
        empty = {"source_version": version, "question_count": 0}
        if self.assessment_store is None:
            return {**empty, "status": "storage_unavailable"}
        if course.course_context is None:
            return {**empty, "status": "course_context_required"}
        if course.course_context_status not in {"reviewed", "validated"}:
            return {**empty, "status": "awaiting_course_context_review"}
        completed = self._bank_jobs.get((course.course_id, version))
        if completed is not None:
            return {
                **empty, "status": "generating", "completed_concepts": completed,
                "total_concepts": len(_course_concepts(course)),
            }
        stored = self.assessment_store.question_bank_status(course.course_id, version)
        if stored["status"] in {"ready", "ready_with_gaps"}:
            return {**stored, "source_version": version}
        saved = {
            **empty,
            "completed_concepts": self.assessment_store.bank_checkpoint_count(course.course_id, version),
            "total_concepts": len(_course_concepts(course)),
        }
        if stored["status"] == "failed":
            return {**stored, **saved}
        return {**saved, "status": "not_generated"}

    def cohort_summary(self, course_id: str) -> dict[str, Any]:
        course = self.courses.get(course_id)
        if course is None:
            raise AssessmentError("course_not_found", f"Published course not found: {course_id}", status_code=404)
        concepts = dict(_course_concepts(course))
        if self.assessment_store is None:
            return {
                "course_id": course_id,
                "student_count": 0,
                "concepts": [],
                "status": "storage_unavailable",
            }
        source_version = course_source_version(course)
        summary = self.assessment_store.cohort_summary(
            course_id=course_id,
            source_version=source_version,
            concepts=concepts,
        )
        bank = self.assessment_store.load_question_bank(course_id, source_version)
        bank_concepts = {
            item["concept_id"]: item.get("status", "unsupported")
            for item in (bank or {}).get("concepts", [])
            if isinstance(item, dict) and isinstance(item.get("concept_id"), str)
        }
        bank_status = self.question_bank_status(course_id)
        summary["assessment_question_bank"] = bank_status
        for item in summary["concepts"]:
            item["assessment_status"] = bank_concepts.get(
                item["concept_id"], bank_status["status"]
            )
        return summary

    def student_course_progress(
        self, course_id: str, student_id: str, *, source_version: str | None = None
    ) -> dict[str, Any]:
        course = self.courses.get(course_id)
        if course is None:
            raise AssessmentError("course_not_found", f"Published course not found: {course_id}", status_code=404)
        if self.assessment_store is None:
            return {
                "course_id": course_id,
                "status": "storage_unavailable",
                "concepts": [],
            }
        version = source_version or course_source_version(course)
        bank = self.assessment_store.load_question_bank(course_id, version)
        if bank is None:
            checkpoints = self.assessment_store.bank_checkpoints(course_id, version)
            if not checkpoints:
                status = self.assessment_store.question_bank_status(course_id, version)
                return {
                    "course_id": course_id,
                    "source_version": version,
                    "status": status["status"],
                    "concepts": [],
                }
            # Build a virtual bank from per-concept checkpoints for topic-scoped sessions.
            all_questions = [q for qs in checkpoints.values() for q in qs]
            seen: dict[str, str] = {}
            for q in all_questions:
                cid = q.get("concept_id")
                if cid and cid not in seen:
                    seen[cid] = q.get("concept_name", cid)
            bank = {
                "concepts": [
                    {"concept_id": cid, "concept_name": name, "status": "supported"}
                    for cid, name in seen.items()
                ],
                "questions": all_questions,
            }

        scope = (course_id, version, student_id)
        # Read job state before SQLite: if a commit races this report, it either
        # contains that commit or still tells the client to refresh.
        with self._coverage_lock:
            pending = sum(key == scope for key in self._coverage_pending.values())
            notice = self._coverage_notices.get(scope)
        progress = self.assessment_store.student_progress(
            course_id=course_id,
            source_version=version,
            student_id=student_id,
        )
        bank_concepts = {
            item["concept_id"]: item
            for item in bank.get("concepts", [])
            if isinstance(item, dict) and isinstance(item.get("concept_id"), str)
        }
        questions_by_concept: dict[str, list[dict[str, Any]]] = {}
        for item in bank.get("questions", []):
            if isinstance(item, dict) and isinstance(item.get("concept_id"), str):
                questions_by_concept.setdefault(item["concept_id"], []).append(item)

        report = []
        for concept_id, bank_concept in bank_concepts.items():
            concept_name = bank_concept["concept_name"]
            evidence = progress.get(concept_id, {})
            scores = evidence.get("scores", [])
            asked_ids = evidence.get("asked_question_ids", set())
            additional = evidence.get("additional_evidence")
            if additional:
                ref = next((r for q in questions_by_concept.get(concept_id, []) for r in q["grounding_refs"]
                            if r["passage_id"] == additional["passage_id"]), None)
                if ref:
                    additional = {**additional, "citation": {
                        k: ref[k] for k in ("filename", "page_number", "line_start", "line_end", "highlight_url")
                    }}
            supported = bank_concept.get("status") == "supported"
            status = evidence_status(scores) if supported else "unsupported"
            remaining_ids = [
                item["question_id"]
                for item in questions_by_concept.get(concept_id, [])
                if item["question_id"] not in asked_ids
            ]
            mastered = is_provisionally_mastered(scores) and supported
            report.append(
                {
                    "concept_id": concept_id,
                    "concept_name": concept_name,
                    "evidence_status": status,
                    "observation_count": len(scores),
                    "answered_question_count": len(scores),
                    "presented_without_score_count": max(0, len(asked_ids) - len(scores)),
                    "average_score": round(sum(scores) / len(scores), 4) if scores else None,
                    "score_range": {
                        "minimum": min(scores),
                        "maximum": max(scores),
                    }
                    if scores
                    else None,
                    "question_count": len(questions_by_concept.get(concept_id, [])),
                    "asked_question_count": len(asked_ids),
                    "remaining_question_count": 0 if mastered or additional else len(remaining_ids),
                    "skipped_as_mastered_count": len(remaining_ids) if mastered else 0,
                    "additional_evidence": additional,
                }
            )
        scores = [score for item in progress.values() for score in item["scores"]]
        grade = final_quiz_score(scores)
        direct = sum(bool(item["observation_count"]) for item in report)
        also_explained = [item["concept_name"] for item in report if item["additional_evidence"] and not item["observation_count"]]

        def names_with(label: str) -> list[str]:
            return [item["concept_name"] for item in report if item["evidence_status"] == label]

        return {
            "course_id": course_id,
            "source_version": version,
            "student_id": student_id,
            "status": "ready",
            "question_limit_per_concept": MAX_QUESTIONS_PER_CONCEPT,
            "question_limit_per_assessment": MAX_QUESTIONS_PER_ASSESSMENT,
            "quiz_report": {
                "completed": grade is not None, "overall_score": grade,
                "scored_question_count": len(scores), "question_limit": QUIZ_QUESTION_LIMIT,
                "strengths": names_with("consistently_demonstrated"),
                "needs_reinforcement": names_with("needs_reinforcement"), "mixed": names_with("mixed"),
                "direct_concept_count": direct, "additional_concepts": also_explained,
                "covered_concept_count": direct + len(also_explained),
                "unassessed_concept_count": len(report) - direct - len(also_explained),
                "single_observation_concept_count": sum(item["observation_count"] == 1 for item in report),
                "first_positive_signals": [c["concept_name"] for c in report if c["observation_count"] == 1 and c["average_score"] >= RETRY_SCORE_THRESHOLD],
                "first_review_signals": [c["concept_name"] for c in report if c["observation_count"] == 1 and c["average_score"] < RETRY_SCORE_THRESHOLD],
            },
            "semantic_coverage_enabled": self.coverage_checker is not None,
            "semantic_grading_enabled": self.rubric_grader is not None,
            "coverage_pending_count": pending,
            "coverage_notice": notice,
            "all_supported_concepts_demonstrated": all(
                item["evidence_status"] in {"consistently_demonstrated", "unsupported"}
                for item in report
            ),
            "concepts": report,
            "limitations": [
                "Provisional mastery requires at least two observations, an average score of 0.80, and no score below 0.65.",
                "Unsupported or unasked concepts are not treated as mastered.",
            ],
        }

    @staticmethod
    def _calculus_demo_questions(bank_questions, selected_ids, starting_difficulty):
        template = next(iter(bank_questions), None)
        if template is None:
            concept_id = selected_ids[0] if selected_ids else "course.topic"
            template = {
                "concept_id": concept_id,
                "objective_ids": (),
                "rubric": {"dimensions": []},
                "grounding_refs": (),
                "content_versions": (),
                "expected_time_ms": 120000,
            }
        concept_id = selected_ids[0] if selected_ids else template.get("concept_id")
        if not isinstance(concept_id, str):
            concept_id = "course.topic"
        repeated_templates = [
            {"prompt_latex": r"Differentiate $\sin(x^2)$.", "choices": (r"$2x\cos(x^2)$", r"$\cos(x^2)$", r"$2x\sin(x^2)$", r"$-\cos(x^2)$"), "correct_choice": "A"},
            {"prompt_latex": r"Differentiate $\ln(x^2)$.", "choices": (r"$\dfrac{2}{x}$", r"$\dfrac{1}{x^2}$", r"$2\ln(x)$", r"$\dfrac{x}{2}$"), "correct_choice": "A"},
            {"prompt_latex": r"Differentiate $\exp((\ln x)^3)$.", "choices": (r"$\dfrac{3(\ln x)^2}{x}\exp((\ln x)^3)$", r"$3(\ln x)^2\exp((\ln x)^3)$", r"$\dfrac{1}{x}\exp((\ln x)^2)$", r"$\exp((\ln x)^3)$"), "correct_choice": "A"},
            {"prompt_latex": r"Differentiate $x^2\ln x$.", "choices": (r"$2x\ln x + x$", r"$x^2 + \ln x$", r"$2x\ln x$", r"$x\ln(x^2)$"), "correct_choice": "A"},
            {"prompt_latex": r"Differentiate $\dfrac{\ln x}{x}$.", "choices": (r"$\dfrac{1-\ln x}{x^2}$", r"$\dfrac{1}{x^2}$", r"$\dfrac{\ln x}{x^2}$", r"$\dfrac{1+\ln x}{x}$"), "correct_choice": "A"},
            {"prompt_latex": r"Differentiate $\cos(3x)$.", "choices": (r"$-3\sin(3x)$", r"$3\sin(3x)$", r"$-\sin(3x)$", r"$\cos(3x)$"), "correct_choice": "A"},
            {"prompt_latex": r"Differentiate $\exp(2x)$.", "choices": (r"$2\exp(2x)$", r"$\exp(2x)$", r"$2x\exp(2x)$", r"$\exp(x^2)$"), "correct_choice": "A"},
            {"prompt_latex": r"Differentiate $(3x+1)^4$.", "choices": (r"$12(3x+1)^3$", r"$4(3x+1)^3$", r"$12(3x+1)^4$", r"$(3x+1)^3$"), "correct_choice": "A"},
            {"prompt_latex": r"Differentiate $\sqrt{x}$.", "choices": (r"$\dfrac{1}{2\sqrt{x}}$", r"$\dfrac{1}{\sqrt{x}}$", r"$2\sqrt{x}$", r"$\dfrac{x}{2}$"), "correct_choice": "A"},
            {"prompt_latex": r"Differentiate $x^3\cos x$.", "choices": (r"$3x^2\cos x-x^3\sin x$", r"$3x^2\cos x+x^3\sin x$", r"$x^3\sin x$", r"$3x^2\sin x$"), "correct_choice": "A"},
            {"prompt_latex": r"Differentiate $\exp(x)\sin x$.", "choices": (r"$\exp(x)(\sin x+\cos x)$", r"$\exp(x)(\sin x-\cos x)$", r"$\exp(x)\cos x$", r"$\exp(x)\sin x$"), "correct_choice": "A"},
            {"prompt_latex": r"Differentiate $\ln(3x)$.", "choices": (r"$\dfrac{1}{x}$", r"$\dfrac{1}{3x}$", r"$\dfrac{3}{x}$", r"$\ln(3)$"), "correct_choice": "A"},
            {"prompt_latex": r"Differentiate $\dfrac{1}{x^3}$.", "choices": (r"$-\dfrac{3}{x^4}$", r"$\dfrac{3}{x^4}$", r"$-\dfrac{1}{3x^2}$", r"$-\dfrac{3}{x^2}$"), "correct_choice": "A"},
            {"prompt_latex": r"Differentiate $\tan(x^2)$.", "choices": (r"$2x\sec^2(x^2)$", r"$\sec^2(x^2)$", r"$2x\tan(x^2)$", r"$2x\cos^2(x^2)$"), "correct_choice": "A"},
            {"prompt_latex": r"Differentiate $\arcsin x$.", "choices": (r"$\dfrac{1}{\sqrt{1-x^2}}$", r"$\dfrac{-1}{\sqrt{1-x^2}}$", r"$\dfrac{1}{1+x^2}$", r"$\sqrt{1-x^2}$"), "correct_choice": "A"},
            {"prompt_latex": r"Differentiate $x^e$.", "choices": (r"$e x^{e-1}$", r"$x^e\ln x$", r"$e x^e$", r"$\dfrac{x^e}{e}$"), "correct_choice": "A"},
            {"prompt_latex": r"Differentiate $(x^2+1)^5$.", "choices": (r"$10x(x^2+1)^4$", r"$5(x^2+1)^4$", r"$10x(x^2+1)^5$", r"$2x(x^2+1)^4$"), "correct_choice": "A"},
            {"prompt_latex": r"Differentiate $\dfrac{x^2}{x+1}$.", "choices": (r"$\dfrac{x^2+2x}{(x+1)^2}$", r"$\dfrac{x^2}{(x+1)^2}$", r"$\dfrac{2x}{(x+1)^2}$", r"$\dfrac{x^2-2x}{(x+1)^2}$"), "correct_choice": "A"},
            {"prompt_latex": r"Differentiate $\exp(-3x)$.", "choices": (r"$-3\exp(-3x)$", r"$3\exp(-3x)$", r"$-\exp(-3x)$", r"$\exp(-3x)$"), "correct_choice": "A"},
            {"prompt_latex": r"Differentiate $x\cos x$.", "choices": (r"$\cos x-x\sin x$", r"$\cos x+x\sin x$", r"$-x\sin x$", r"$\cos x-\sin x$"), "correct_choice": "A"},
        ]
        repeated = []
        for index, template_question in enumerate(repeated_templates, start=1):
            choice_ids = ("A", "B", "C", "D")
            repeated.append({
                **template,
                "concept_id": concept_id,
                "question_id": f"local-calculus-mc-{index:02d}-{uuid4().hex[:8]}",
                "objective_ids": tuple(template.get("objective_ids", ())),
                "question_type": "multiple_choice",
                "difficulty_level": starting_difficulty,
                "prompt_latex": template_question["prompt_latex"],
                "figure": None,
                "choices": tuple(
                    {"choice_id": choice_id, "content_latex": value}
                    for choice_id, value in zip(choice_ids, template_question["choices"])
                ),
                "answer_key": {"correct_choice_ids": [template_question["correct_choice"]]},
                "repeat_demo": True,
                "multiple_choice_demo": True,
            })
        return repeated

    def course_progress(self, assessment_id: str) -> dict[str, Any]:
        state = self._state(assessment_id)
        if not state.course_wide or state.question_bank_source_version is None:
            raise AssessmentError(
                "course_progress_unavailable",
                "Course-wide progress is available only for adaptive course assessments.",
                status_code=409,
            )
        progress = self.student_course_progress(
            state.course_id,
            state.user_id,
            source_version=state.question_bank_source_version,
        )
        if state.repeat_demo:
            limit = self._question_limit(state)
            progress["question_limit_per_assessment"] = limit
            report = progress.setdefault("quiz_report", {})
            report["question_limit"] = limit
            scores = [
                item.correctness_score
                for item in state.evaluations
                if item.correctness_score is not None
            ]
            scored_count = len(scores)
            report["scored_question_count"] = scored_count
            if scored_count >= limit:
                report["completed"] = True
                report["overall_score"] = final_quiz_score(scores)
        return progress

    def start_course_assessment(
        self,
        *,
        course_id: str,
        student_id: str,
        concept_ids: list[str] | None = None,
        repeat_demo: bool = False,
        starting_difficulty: int = 2,
        diagnostic_logging: bool = False,
        tutoring_history_signal: dict[str, Any] | None = None,
        linked_tutoring_session_id: str | None = None,
    ) -> dict[str, Any]:
        course = self.courses.get(course_id)
        if course is None or course_id not in self.indexes:
            raise AssessmentError("course_not_found", f"Published course not found: {course_id}", status_code=404)
        if not 1 <= starting_difficulty <= 5:
            raise AssessmentError("invalid_difficulty", "Starting difficulty must be between 1 and 5.")
        clean_student_id = student_id.strip()
        if not re.fullmatch(
            r"(?:student|anon)-[A-Za-z0-9_.-]{2,72}", clean_student_id
        ):
            raise AssessmentError(
                "invalid_student_id",
                "Use a pseudonymous ID such as student-4f82a1 or anon-7ac391; do not use a name or email.",
            )
        if self.assessment_store is None:
            raise AssessmentError(
                "assessment_storage_unavailable",
                "Adaptive assessments require the local SQLite assessment store.",
                status_code=503,
            )

        source_version = course_source_version(course)
        selected_ids = tuple(concept_ids) if concept_ids is not None else None

        if selected_ids is not None:
            if not selected_ids:
                raise AssessmentError(
                    "no_concepts_selected",
                    "Select at least one topic to start the assessment.",
                )
            if course.course_context_status not in {"reviewed", "validated"}:
                raise AssessmentError(
                    "awaiting_course_context_review",
                    "Review and approve Course Context before generating questions.",
                    status_code=409,
                )
            existing = self.assessment_store.bank_checkpoints(course_id, source_version)
            missing = frozenset(selected_ids) - existing.keys()
            if missing:
                try:
                    build_question_bank(
                        course,
                        CourseRetrievalIndex(course),
                        self.question_generation_provider,
                        concept_ids=missing,
                        checkpoint_store=self.assessment_store,
                    )
                except QuestionBankGenerationError as error:
                    raise AssessmentError(
                        "question_bank_generation_failed", str(error), status_code=503
                    ) from error
            checkpoints = self.assessment_store.bank_checkpoints(course_id, source_version)
            bank_questions = [q for cid in selected_ids for q in checkpoints.get(cid, [])]
        else:
            bank = self.assessment_store.load_question_bank(course_id, source_version)
            if bank is None or course.course_context_status not in {"reviewed", "validated"}:
                bank_status = self.question_bank_status(course_id)
                messages = {
                    "generating": "The assessment question bank is being generated. Wait until it is ready.",
                    "provider_required": "Configure a DP model provider, then generate the course question bank.",
                    "awaiting_course_context_review": "Review and approve Course Context before generating questions.",
                    "course_context_required": "Course Context is required before generating questions.",
                }
                message = messages.get(
                    bank_status["status"],
                    bank_status.get("error")
                    or "Generate or repair the course question bank before starting an assessment.",
                )
                raise AssessmentError(
                    "question_bank_unavailable",
                    message,
                    status_code=409,
                )
            bank_questions = bank.get("questions", [])

        student_progress = self.assessment_store.student_progress(
            course_id=course_id,
            source_version=source_version,
            student_id=clean_student_id,
        )
        if sum(len(item["scores"]) for item in student_progress.values()) >= QUIZ_QUESTION_LIMIT:
            return {
                "assessment_session_id": None, "course_id": course_id, "status": "complete",
                "assessment_complete": True, "question": None, "summary": None,
                "course_progress": self.student_course_progress(course_id, clean_student_id, source_version=source_version),
            }
        mastered = {
            concept_id
            for concept_id, evidence in student_progress.items()
            if is_provisionally_mastered(evidence["scores"])
        }
        concepts = _course_concepts(course)
        assessment_id = self._id("assessment")
        versions = sorted(
            {
                document.content_version
                for document in course.documents
                if document.document_type in {"lecture_notes", "textbook"}
            }
        )
        state = AssessmentSessionState(
            assessment_session_id=assessment_id,
            course_id=course_id,
            session_id=assessment_id,
            user_id=clean_student_id,
            created_at=self._clock(),
            correlation_id=self._id("correlation"),
            allowed_question_types=tuple(BANK_QUESTION_TYPES),
            target_concept="course-wide",
            current_difficulty=starting_difficulty,
            course_context_version="+".join(versions),
            retrieval_snapshot_id=f"assessment-bank-{source_version[:16]}",
            diagnostic_logging=diagnostic_logging,
            tutoring_history_signal=tutoring_history_signal or {
                "summary_ref": None,
                "prerequisite_gap_active": None,
                "recent_help_level": None,
            },
            linked_tutoring_session_id=linked_tutoring_session_id,
            course_wide=True,
            course_concepts=concepts,
            concept_scopes={
                c["id"]: c["summary"] for c in (course.course_context or {}).get("Concept", [])
                if isinstance(c, dict) and isinstance(c.get("id"), str) and isinstance(c.get("summary"), str)
            },
            question_bank_source_version=source_version,
            mastered_concepts=mastered,
            selected_concept_ids=selected_ids,
            repeat_demo=repeat_demo,
        )
        if repeat_demo:
            bank_questions = self._calculus_demo_questions(bank_questions, selected_ids, starting_difficulty)

        question_counts: dict[str, int] = {}
        previously_asked = {
            concept_id: evidence["asked_question_ids"]
            for concept_id, evidence in student_progress.items()
        }
        for item in bank_questions:
            concept_id = item.get("concept_id")
            question_id = item.get("question_id")
            if not isinstance(concept_id, str) or not isinstance(question_id, str):
                continue
            count = question_counts.get(concept_id, 0)
            if (
                (not item.get("repeat_demo") and count >= MAX_QUESTIONS_PER_CONCEPT)
                or concept_id in mastered
                or question_id in previously_asked.get(concept_id, set())
            ):
                if concept_id in mastered and question_id not in previously_asked.get(concept_id, set()):
                    state.skipped_question_ids.append(question_id)
                continue
            question_counts[concept_id] = count + 1
            state.question_queue.append(self._question_from_bank(item, state))

        self.sessions[assessment_id] = state
        self._event(
            state,
            "assessment_started",
            {
                "course_wide": True,
                "student_id": clean_student_id,
                "question_limit": self._question_limit(state),
                "remaining_question_count": len(state.question_queue),
                "mastered_concepts": sorted(mastered),
                "skipped_mastered_question_count": len(state.skipped_question_ids),
            },
        )
        question = self._next_course_question(state)
        if question is None:
            summary = self.end(assessment_id)
            return {
                "assessment_session_id": assessment_id,
                "course_id": course_id,
                "status": state.status,
                "question": None,
                "assessment_complete": True,
                "summary": summary,
                "course_progress": self.course_progress(assessment_id),
            }
        return self.snapshot(assessment_id, include_restricted=False, question=question)

    def _question_from_bank(
        self, item: dict[str, Any], state: AssessmentSessionState
    ) -> AssessmentQuestion:
        question_id = self._id("assessment-question")
        return AssessmentQuestion(
            record_id=question_id,
            record_type="AssessmentQuestion",
            schema_version="0.1",
            created_at=self._clock(),
            producer="assessment",
            status="validated",
            correlation_id=state.correlation_id,
            assessment_question_id=question_id,
            assessment_session_id=state.assessment_session_id,
            question_id=item["question_id"],
            attempt_id=self._id("attempt"),
            course_id=state.course_id,
            concept_ids=(item["concept_id"],),
            objective_ids=tuple(item["objective_ids"]),
            difficulty_level=item["difficulty_level"],
            question_type=item["question_type"],
            prompt_latex=item["prompt_latex"],
            figure=item.get("figure"),
            choices=tuple(item["choices"]),
            answer_key=item["answer_key"],
            rubric=item["rubric"],
            grounding_refs=tuple(item["grounding_refs"]),
            content_versions=tuple(item["content_versions"]),
            retrieval_snapshot_id=state.retrieval_snapshot_id,
            expected_time_ms=item["expected_time_ms"],
        )

    def start(
        self,
        *,
        course_id: str,
        concept: str,
        allowed_question_types: tuple[str, ...],
        starting_difficulty: int = 2,
        user_id: str = "local-demo-student",
        diagnostic_logging: bool = False,
        tutoring_history_signal: dict[str, Any] | None = None,
        linked_tutoring_session_id: str | None = None,
    ) -> dict[str, Any]:
        course = self.courses.get(course_id)
        index = self.indexes.get(course_id)
        if course is None or index is None:
            raise AssessmentError("course_not_found", f"Published course not found: {course_id}", status_code=404)
        selected_types = tuple(dict.fromkeys(allowed_question_types))
        if not selected_types or any(value not in QUESTION_TYPES for value in selected_types):
            raise AssessmentError("invalid_question_types", "Choose at least one supported question type.")
        if not 1 <= starting_difficulty <= 5:
            raise AssessmentError("invalid_difficulty", "Starting difficulty must be between 1 and 5.")
        clean_concept = concept.strip()
        if not clean_concept:
            raise AssessmentError("concept_required", "Choose a concept from the course notes.")
        content_versions = "+".join(
            document.content_version
            for document in course.documents
            if document.document_type == "lecture_notes"
        )
        if not content_versions:
            raise AssessmentError(
                "insufficient_grounding",
                "Assessment requires at least one lecture-notes source; syllabus and textbook content are not eligible in V1.",
            )
        assessment_id = self._id("assessment")
        state = AssessmentSessionState(
            assessment_session_id=assessment_id,
            course_id=course_id,
            session_id=assessment_id,
            user_id=user_id,
            created_at=self._clock(),
            correlation_id=self._id("correlation"),
            allowed_question_types=selected_types,
            target_concept=clean_concept,
            current_difficulty=starting_difficulty,
            course_context_version=content_versions,
            retrieval_snapshot_id=f"local-index-{content_versions}",
            diagnostic_logging=diagnostic_logging,
            tutoring_history_signal=tutoring_history_signal or {
                "summary_ref": None,
                "prerequisite_gap_active": None,
                "recent_help_level": None,
            },
            linked_tutoring_session_id=linked_tutoring_session_id,
        )
        self.sessions[assessment_id] = state
        self._event(state, "assessment_started", {"concept": clean_concept})
        question = self._generate_next_question(state)
        return self.snapshot(assessment_id, include_restricted=False, question=question)

    def _quiz_already_submitted(self, state: AssessmentSessionState) -> bool:
        return bool(
            state.course_wide and self.assessment_store and state.question_bank_source_version
            and self.assessment_store.quiz_completed(state.course_id, state.question_bank_source_version, state.user_id)
        )

    def _finished_quiz_result(self, state: AssessmentSessionState) -> dict[str, Any]:
        assessment_id = state.assessment_session_id
        return {
            "assessment_session_id": assessment_id, "status": "complete", "assessment_complete": True,
            "question": None, "summary": self.end(assessment_id), "course_progress": self.course_progress(assessment_id),
        }

    @contextmanager
    def _updating_session(self, assessment_id: str) -> Iterator[AssessmentSessionState]:
        state = self._state(assessment_id)
        if not state.update_lock.acquire(blocking=False):
            raise AssessmentError("response_in_progress", "Wait for the current assessment response to finish.", status_code=409)
        try:
            yield state
        finally:
            state.update_lock.release()

    def submit_response(self, assessment_id: str, response: str) -> dict[str, Any]:
        with self._updating_session(assessment_id) as state:
            state.answer_processing = True
            try:
                return self._submit_response(state, response)
            finally:
                state.answer_processing = False

    def _submit_response(self, state: AssessmentSessionState, response: str) -> dict[str, Any]:
        assessment_id = state.assessment_session_id
        if self._quiz_already_submitted(state):
            return self._finished_quiz_result(state)
        question = state.active_question
        if question is None or state.status != "active":
            raise AssessmentError("no_active_question", "There is no active assessment question.", status_code=409)
        clean_response = response.strip()
        if not clean_response:
            raise AssessmentError("response_required", "Enter a response before submitting.")
        attempt_number = state.active_attempt_count + 1 if state.course_wide else 1
        turn_id = (
            f"assessment-turn-{state.question_number}-attempt-{attempt_number}"
            if state.course_wide
            else f"assessment-turn-{state.question_number}"
        )
        request = TypedSubmissionInput(
            user_id=state.user_id,
            course_id=state.course_id,
            session_id=state.session_id,
            turn_id=turn_id,
            question_id=question.question_id,
            attempt_id=question.attempt_id,
            submitted_text=response,
            evidence_kind="initial_attempt" if attempt_number == 1 else "revision",
            consent_flags={"diagnostic_logging": state.diagnostic_logging},
        )
        submission = self._evidence_pipeline.capture_typed_submission(request)
        evidence = self._evidence_pipeline.build_student_evidence(submission, request)
        response_time_ms, timing_quality = _elapsed(question.presented_at, self._clock())
        evaluation = self._evaluate(state, question, evidence, response_time_ms, timing_quality)
        repeat_demo = state.repeat_demo
        needs_retry = (
            not repeat_demo
            and state.course_wide
            and evaluation.correctness_score is not None
            and evaluation.correctness_score < RETRY_SCORE_THRESHOLD
        )
        if state.course_wide:
            state.active_attempt_count = attempt_number
        self._event(
            state,
            "assessment_response_received",
            {
                "question_id": question.assessment_question_id,
                "attempt_id": question.attempt_id,
                "attempt_number": attempt_number,
                "turn_id": turn_id,
                "submission_id": submission.submission_id,
                "evidence_id": evidence.evidence_id,
                "evidence_kind": request.evidence_kind,
                "preserved_input": response,
                "response_time_ms": response_time_ms,
                "timing_quality": timing_quality,
            },
        )
        self._event(
            state,
            "assessment_evaluated",
            {
                "question_id": question.assessment_question_id,
                "attempt_number": attempt_number,
                "evaluation": _evaluation_dict(evaluation),
            },
        )

        if needs_retry and attempt_number < MAX_ATTEMPTS_PER_QUESTION:
            retry_prompt = self._retry_guidance(question, evaluation, attempt_number)
            state.active_retry_prompt = retry_prompt
            state.active_question = replace(
                question,
                status="active",
                attempt_id=self._id("attempt"),
                presented_at=self._clock(),
            )
            state.status = "active"
            self._event(
                state,
                "assessment_retry_guidance_presented",
                {
                    "question_id": question.assessment_question_id,
                    "attempt_number": attempt_number,
                    "max_attempts": MAX_ATTEMPTS_PER_QUESTION,
                    "retry_prompt": retry_prompt,
                },
            )
            return {
                "assessment_session_id": assessment_id,
                "status": state.status,
                "evaluation": _evaluation_dict(evaluation),
                "retry_required": True,
                "retry_prompt": retry_prompt,
                "attempt_number": attempt_number,
                "max_attempts": MAX_ATTEMPTS_PER_QUESTION,
                "question": _public_question(state.active_question),
                "question_number": state.question_number,
                "question_limit": self._question_limit(state),
                "course_progress": self.course_progress(assessment_id),
            }

        scored_count = 0
        if state.course_wide and not repeat_demo:
            scored_count = self._record_course_observation(state, question, evaluation)
            if scored_count is None:
                # Another open session scored the twentieth question first.
                return self._finished_quiz_result(state)
        state.evaluations.append(evaluation)
        state.active_question = replace(question, status="evaluated")
        if needs_retry or scored_count == QUIZ_QUESTION_LIMIT:
            state.completed_questions.append(replace(question, status="closed"))
            state.active_question = None
            state.active_retry_prompt = None
            state.status = "ready"
            result: dict[str, Any] = {}
            if needs_retry:
                final_feedback = self._retry_limit_feedback(question)
                result.update({
                    "retry_limit_reached": True,
                    "attempt_number": attempt_number,
                    "max_attempts": MAX_ATTEMPTS_PER_QUESTION,
                    "final_feedback": final_feedback,
                })
                self._event(state, "assessment_retry_limit_reached", {
                    **result, "question_id": question.assessment_question_id,
                    "correctness_score": evaluation.correctness_score,
                })
            next_question = None if scored_count == QUIZ_QUESTION_LIMIT else self._next_course_question(state)
            result.update({
                "assessment_session_id": assessment_id,
                "evaluation": _evaluation_dict(evaluation),
                "question": _public_question(next_question),
                "question_number": state.question_number,
                "question_limit": self._question_limit(state),
                "assessment_complete": next_question is None,
            })
            if next_question is None:
                result["summary"] = self.end(assessment_id)
            result["status"] = state.status
            result["course_progress"] = self.course_progress(assessment_id)
            return result

        state.active_retry_prompt = None
        state.status = "awaiting_rating"
        result = {
            "assessment_session_id": assessment_id,
            "status": state.status,
            "evaluation": _evaluation_dict(evaluation),
            "rating_options": ["too_easy", "just_right", "too_hard"],
        }
        if state.course_wide:
            result["question_number"] = state.question_number
            result["question_limit"] = self._question_limit(state)
            result["course_progress"] = self.course_progress(assessment_id)
        return result

    def _retry_guidance(
        self,
        question: AssessmentQuestion,
        evaluation: AssessmentEvaluation,
        attempt_number: int,
    ) -> str:
        weakest_dimension = min(
            evaluation.dimension_results,
            key=lambda item: item.get("earned", 1.0),
            default={},
        ).get("dimension")
        focus = {
            "concept": "the central idea",
            "method": "why or when the method applies",
            "execution": "the reasoning step",
            "communication": "how the evidence supports your explanation",
        }.get(weakest_dimension, "the course evidence")

        if question.question_type == "multiple_choice":
            if attempt_number == 1:
                prompt = (
                    "Re-read the cited course passage and identify its main claim. "
                    "Which option is fully supported by that evidence?"
                )
            else:
                prompt = (
                    "Compare each option with the exact wording of the cited passage. "
                    "Rule out choices that add claims the source does not support."
                )
        elif question.question_type == "true_false":
            prompt = (
                "Break the statement into its key claim and compare it with the cited "
                "passage. Is the claim accurate as written?"
            )
        elif evaluation.omitted_elements:
            prompt = (
                "Your explanation is missing one or more key ideas. Revisit the cited "
                "passage and explain the relationship or condition in your own words."
            )
        else:
            prompt = (
                "Revisit the cited passage and walk through the reasoning step by step, "
                "connecting it to the question."
            )

        remaining = MAX_ATTEMPTS_PER_QUESTION - attempt_number
        retry_label = "retry remains" if remaining == 1 else "retries remain"
        return (
            f"Let's focus on {focus}. {prompt} "
            f"This was attempt {attempt_number} of {MAX_ATTEMPTS_PER_QUESTION}; "
            f"{remaining} {retry_label}."
        )

    def _retry_limit_feedback(self, question: AssessmentQuestion) -> str:
        answer = question.answer_key
        if question.question_type == "multiple_choice":
            correct_ids = answer.get("correct_choice_ids", [])
            choices = {item["choice_id"]: item["content_latex"] for item in question.choices}
            supported_answers = [
                f"{choice_id}: {choices[choice_id]}"
                for choice_id in correct_ids
                if choice_id in choices
            ]
            if supported_answers:
                return (
                    "Three attempts used. The course-supported answer is "
                    + "; ".join(supported_answers)
                    + "."
                )
        elif question.question_type == "true_false":
            correct_boolean = answer.get("correct_boolean")
            if isinstance(correct_boolean, bool):
                return (
                    "Three attempts used. According to the cited course passage, "
                    f"the statement is {str(correct_boolean).lower()}."
                )
        else:
            expected_answer = answer.get("expected_answer_latex")
            if isinstance(expected_answer, str) and expected_answer.strip():
                return (
                    "Three attempts used. A course-grounded answer is: "
                    f"{expected_answer}"
                )
            required_elements = answer.get("required_elements", [])
            if required_elements:
                return (
                    "Three attempts used. A complete answer should include: "
                    + ", ".join(str(item) for item in required_elements)
                    + "."
                )
        return (
            "Three attempts used. Review the cited course passages for the "
            "supported answer before moving on."
        )

    def rate_and_continue(
        self,
        assessment_id: str,
        *,
        rating: str,
        comment: str | None = None,
    ) -> dict[str, Any]:
        with self._updating_session(assessment_id) as state:
            return self._rate_and_continue(state, rating, comment)

    def _rate_and_continue(
        self, state: AssessmentSessionState, rating: str, comment: str | None
    ) -> dict[str, Any]:
        assessment_id = state.assessment_session_id
        if self._quiz_already_submitted(state):
            return self._finished_quiz_result(state)
        if state.status != "awaiting_rating" or not state.evaluations or state.active_question is None:
            raise AssessmentError("rating_not_expected", "A question result must be awaiting a rating.", status_code=409)
        if rating not in RATINGS:
            raise AssessmentError("invalid_rating", "Rating must be too_easy, just_right, or too_hard.")
        evaluation = state.evaluations[-1]
        question = state.active_question
        rating_record = QuestionRating(
            record_id=self._id("rating"),
            record_type="QuestionRating",
            schema_version="0.1",
            created_at=self._clock(),
            producer="assessment",
            status="recorded",
            correlation_id=state.correlation_id,
            rating_id="",
            assessment_session_id=state.assessment_session_id,
            assessment_question_id=question.assessment_question_id,
            evaluation_id=evaluation.evaluation_id,
            user_id=state.user_id,
            perceived_difficulty=rating,
            comment=(comment or "").strip() or None,
            submitted_at=self._clock(),
        )
        rating_record = replace(rating_record, rating_id=rating_record.record_id)
        decision = self._difficulty_decision(state, question, evaluation, rating_record)
        state.ratings.append(rating_record)
        state.difficulty_decisions.append(decision)
        state.completed_questions.append(replace(question, status="closed"))
        state.active_question = None
        state.active_attempt_count = 0
        state.active_retry_prompt = None
        state.current_difficulty = decision.next_level
        state.status = "ready"
        self._event(state, "assessment_rating_recorded", {"rating": asdict(rating_record)})
        self._event(state, "assessment_difficulty_decided", {"decision": asdict(decision)})
        engine_handoff = self._handoff_to_tutoring_engine(
            state, question, evaluation, rating_record, decision
        )
        next_question = (
            self._next_course_question(state)
            if state.course_wide
            else self._generate_next_question(state)
        )
        result = {
            "assessment_session_id": assessment_id,
            "difficulty_decision": asdict(decision),
            "question": _public_question(next_question),
            "tutoring_engine_handoff": engine_handoff,
            "status": state.status,
        }
        if state.course_wide:
            result["question_number"] = state.question_number
            result["question_limit"] = self._question_limit(state)
            result["course_progress"] = self.course_progress(assessment_id)
            if next_question is None:
                result.update(
                    {
                        "assessment_complete": True,
                        "summary": self.end(assessment_id),
                        "status": state.status,
                    }
                )
            else:
                result["assessment_complete"] = False
        return result

    def skip_question(self, assessment_id: str) -> dict[str, Any]:
        """Move to the next question without scoring or rating the skipped question."""
        state = self._state(assessment_id)
        if state.status not in {"active", "awaiting_rating"}:
            raise AssessmentError("no_active_question", "There is no question to skip.", status_code=409)
        question = state.active_question
        if question is None:
            raise AssessmentError("no_active_question", "There is no active assessment question.", status_code=409)

        state.completed_questions.append(replace(question, status="closed"))
        state.active_question = None
        state.active_retry_prompt = None
        state.active_attempt_count = 0
        state.status = "ready"
        self._event(state, "assessment_question_skipped", {
            "question_id": question.assessment_question_id,
            "question_number": state.question_number,
        })

        next_question = self._next_course_question(state)
        result: dict[str, Any] = {
            "assessment_session_id": assessment_id,
            "status": state.status,
            "assessment_complete": next_question is None,
            "question": _public_question(next_question),
            "question_number": state.question_number,
            "question_limit": self._question_limit(state),
            "skipped_question": True,
            "course_progress": self.course_progress(assessment_id),
        }
        if next_question is None:
            result["summary"] = self.end(assessment_id)
        return result

    def snapshot(
        self,
        assessment_id: str,
        *,
        include_restricted: bool = False,
        question: AssessmentQuestion | None = None,
    ) -> dict[str, Any]:
        state = self._state(assessment_id)
        active = question or state.active_question
        result: dict[str, Any] = {
            "assessment_session_id": state.assessment_session_id,
            "course_id": state.course_id,
            "status": state.status,
            "current_difficulty": state.current_difficulty,
            "target_concept": state.target_concept,
            "completed_question_count": len(state.completed_questions),
            "question_number": state.question_number,
            "question_limit": self._question_limit(state) if state.course_wide else None,
            "course_wide": state.course_wide,
            "question": _public_question(active) if active else None,
            "retry_required": state.active_retry_prompt is not None,
            "retry_prompt": state.active_retry_prompt,
            "answer_processing": state.answer_processing,
            "attempt_number": max(1, state.active_attempt_count),
            "max_attempts": MAX_ATTEMPTS_PER_QUESTION if state.course_wide else 1,
            "evaluation": _evaluation_dict(state.evaluations[-1]) if state.status == "awaiting_rating" and state.evaluations else None,
            "summary": state.final_summary,
            "session_record": self._session_record(state),
        }
        if state.course_wide:
            result["course_progress"] = self.course_progress(assessment_id)
            result["selected_concept_ids"] = list(state.selected_concept_ids) if state.selected_concept_ids is not None else None
        if include_restricted and active:
            result["restricted_question"] = asdict(active)
        return result

    def end(self, assessment_id: str) -> dict[str, Any]:
        with self._updating_session(assessment_id) as state:
            return self._end(state)

    def _end(self, state: AssessmentSessionState) -> dict[str, Any]:
        assessment_id = state.assessment_session_id
        if state.final_summary is not None:
            return state.final_summary
        if state.active_question is not None and state.status == "awaiting_rating":
            state.completed_questions.append(replace(state.active_question, status="closed"))
        state.active_question = None
        state.active_attempt_count = 0
        state.active_retry_prompt = None
        state.status = "complete"
        scores = [
            value.correctness_score
            for value in state.evaluations[: len(state.completed_questions)]
            if value.correctness_score is not None
        ]
        enough = bool(state.completed_questions)
        quiz_report = self.course_progress(assessment_id).get("quiz_report") if state.course_wide else None
        summary_id = self._id("assessment-summary")
        question_results = []
        ratings = {item.assessment_question_id: item for item in state.ratings}
        for index, question in enumerate(state.completed_questions):
            evaluation = state.evaluations[index]
            rating = ratings.get(question.assessment_question_id)
            question_results.append(
                {
                    "assessment_question_id": question.assessment_question_id,
                    "evaluation_id": evaluation.evaluation_id,
                    "question_type": question.question_type,
                    "difficulty_level": question.difficulty_level,
                    "correctness_score": evaluation.correctness_score,
                    "rating_id": rating.rating_id if rating else None,
                }
            )
        concept_evidence = []
        if enough and state.course_wide:
            grouped: dict[str, list[tuple[AssessmentQuestion, AssessmentEvaluation]]] = {}
            for question, evaluation in zip(
                state.completed_questions, state.evaluations, strict=False
            ):
                for concept_id in question.concept_ids:
                    grouped.setdefault(concept_id, []).append((question, evaluation))
            for concept_id, observations in grouped.items():
                concept_scores = [
                    item.correctness_score
                    for _, item in observations
                    if item.correctness_score is not None
                ]
                concept_evidence.append(
                    {
                        "concept_id": concept_id,
                        "assessment_question_ids": [
                            question.assessment_question_id for question, _ in observations
                        ],
                        "observation_count": len(observations),
                        "evidence_status": evidence_status(concept_scores),
                        "score_range": {
                            "minimum": min(concept_scores),
                            "maximum": max(concept_scores),
                        }
                        if concept_scores
                        else None,
                        "limitations": [
                            "This is assessment evidence, not a certified mastery determination."
                        ],
                    }
                )
        elif enough:
            concept_evidence.append(
                {
                    "concept_id": state.target_concept,
                    "assessment_question_ids": [
                        item.assessment_question_id for item in state.completed_questions
                    ],
                    "observation_count": len(state.completed_questions),
                    "evidence_status": _evidence_status(scores, len(state.completed_questions)),
                    "score_range": {
                        "minimum": min(scores),
                        "maximum": max(scores),
                    }
                    if scores
                    else None,
                    "limitations": [
                        "This is assessment evidence, not a certified mastery determination."
                    ],
                }
            )
        summary = {
            "record_id": summary_id,
            "record_type": "AssessmentSummary",
            "schema_version": "0.1",
            "created_at": self._clock(),
            "producer": "assessment",
            "status": (
                "insufficient_evidence"
                if not enough
                else "partial"
                if quiz_report is not None and not quiz_report["completed"]
                else "completed"
            ),
            "correlation_id": state.correlation_id,
            "assessment_summary_id": summary_id,
            "assessment_session_id": state.assessment_session_id,
            "course_id": state.course_id,
            "session_id": state.session_id,
            "user_id": state.user_id,
            "completed_question_count": len(state.completed_questions),
            "question_results": question_results,
            "concept_evidence": concept_evidence,
            "difficulty_history": [
                {
                    "assessment_question_id": decision.assessment_question_id,
                    "difficulty_decision_id": decision.difficulty_decision_id,
                    "presented_level": decision.previous_level,
                    "next_level": decision.next_level,
                }
                for decision in state.difficulty_decisions
            ],
            "content_versions": state.course_context_version.split("+"),
            "retrieval_snapshot_id": state.retrieval_snapshot_id,
            "limitations": [
                "Scores are provisional evidence from the frozen quiz rubric, not a certification of mastery."
            ],
            "summary_policy_version": "assessment-summary@0.1",
        }
        if quiz_report is not None:
            summary["quiz_report"] = quiz_report
        state.final_summary = summary
        self._event(state, "assessment_completed", {"summary": summary})
        return summary

    def activity(self, assessment_id: str) -> list[dict[str, Any]]:
        return list(self._state(assessment_id).activity)

    def _record_course_observation(
        self,
        state: AssessmentSessionState,
        question: AssessmentQuestion,
        evaluation: AssessmentEvaluation,
    ) -> int | None:
        if self.assessment_store is None or state.question_bank_source_version is None:
            raise AssessmentError(
                "assessment_storage_unavailable",
                "The student response could not be saved to course progress.",
                status_code=503,
            )
        if evaluation.correctness_score is None:
            self._event(
                state,
                "assessment_observation_not_recorded",
                {"reason": "evaluation_has_no_correctness_score"},
            )
            return 0
        concept_id = question.concept_ids[0]
        try:
            count = self.assessment_store.record_observation(
                evaluation_id=evaluation.evaluation_id,
                assessment_id=state.assessment_session_id,
                course_id=state.course_id,
                source_version=state.question_bank_source_version,
                student_id=state.user_id,
                concept_id=concept_id,
                question_id=question.question_id,
                score=evaluation.correctness_score,
                created_at=evaluation.created_at,
            )
        except QuestionNotPending as error:
            raise AssessmentError("question_not_pending", str(error), status_code=409) from error
        if count is None:
            return None
        progress = self.assessment_store.student_progress(
            course_id=state.course_id,
            source_version=state.question_bank_source_version,
            student_id=state.user_id,
        )
        self._schedule_additional_coverage(state, question, evaluation.evaluation_id, progress)
        scores = progress.get(concept_id, {}).get("scores", [])
        if not state.repeat_demo and is_provisionally_mastered(scores) and concept_id not in state.mastered_concepts:
            state.mastered_concepts.add(concept_id)
            skipped = [
                item.question_id
                for item in state.question_queue
                if concept_id in item.concept_ids
            ]
            state.question_queue = [
                item
                for item in state.question_queue
                if concept_id not in item.concept_ids
            ]
            state.skipped_question_ids.extend(skipped)
            self._event(
                state,
                "assessment_mastery_skip_applied",
                {
                    "concept_id": concept_id,
                    "evidence_status": evidence_status(scores),
                    "observation_count": len(scores),
                    "skipped_question_ids": skipped,
                },
            )
        return count

    def _schedule_additional_coverage(
        self, state: AssessmentSessionState, question: AssessmentQuestion,
        evaluation_id: str, already_seen: dict[str, dict[str, Any]],
    ) -> None:
        checker, store = self.coverage_checker, self.assessment_store
        if checker is None or store is None or state.question_bank_source_version is None:
            return
        # Capture the resolved item's inputs now. The worker must not read or
        # mutate the active question, attempt counter, or changing question queue.
        attempts = {
            event["details"]["evidence_id"]: event["details"]["preserved_input"]
            for event in state.activity if event["event"] == "assessment_response_received"
            and event["details"]["question_id"] == question.assessment_question_id
        }
        if not any(has_explanation(text) for text in attempts.values()):
            return
        remaining = tuple(state.question_queue)
        if not remaining:
            return
        names, scopes = dict(state.course_concepts), dict(state.concept_scopes)
        used_names = {names[cid].casefold() for cid in already_seen if cid in names}
        key = (state.course_id, state.question_bank_source_version, state.user_id)

        def unverified(reason: str) -> None:
            notice = f"{reason} No additional topic was skipped for this answer; its grade is unchanged."
            with self._coverage_lock:
                self._coverage_notices[key] = notice
            self._event(state, "assessment_additional_coverage_unverified", {
                "question_id": question.question_id, "evaluation_id": evaluation_id, "notice": notice,
            })

        def verify() -> list[AdditionalCoverage]:
            passages: dict[str, dict[str, dict[str, Any]]] = {}
            for item in remaining:
                cid = item.concept_ids[0]
                if names[cid].casefold() in used_names:
                    continue
                refs = passages.setdefault(cid, {})
                for ref in item.grounding_refs:
                    if ref["source_type"] in {"lecture_notes", "textbook"} and ref.get("text"):
                        refs.setdefault(ref["passage_id"], ref)
            targets = []
            for cid, refs in passages.items():
                if refs:
                    notes = {pid: r["text"] for pid, r in refs.items() if r["source_type"] == "lecture_notes"}
                    texts = notes or {pid: r["text"] for pid, r in refs.items()}
                    targets.append(CoverageTarget(cid, names[cid], scopes.get(cid, ""), texts))
            matches = checker.check(question, names[question.concept_ids[0]], attempts, targets)
            return store.record_verified_coverage(evaluation_id, matches) if matches else []

        def finished(future: Future[list[AdditionalCoverage]]) -> None:
            try:
                error = future.exception()
                if error is not None:
                    _log.warning("Additional coverage check failed for %s (%s)", evaluation_id, type(error).__name__)
                    unverified(str(error) if isinstance(error, SemanticCheckError) else "Additional verification failed.")
                elif verified := future.result():
                    self._event(state, "assessment_additional_coverage_verified", {
                        "question_id": question.question_id, "evaluation_id": evaluation_id,
                        "concepts": [asdict(match) for match in verified], "verification_policy": "local-semantic-coverage@1",
                    })
            finally:
                with self._coverage_lock:
                    self._coverage_pending.pop(evaluation_id, None)

        with self._coverage_lock:
            full = len(self._coverage_pending) >= MAX_PENDING_COVERAGE
            if not full:
                self._coverage_pending[evaluation_id] = key
                self._coverage_notices.pop(key, None)
        if full:
            unverified("The local coverage queue is full.")
            return
        try:
            self._coverage_worker.submit(verify).add_done_callback(finished)
        except RuntimeError as error:
            with self._coverage_lock:
                self._coverage_pending.pop(evaluation_id, None)
            _log.warning("Could not schedule additional coverage for %s: %s", evaluation_id, error)
            unverified("The local coverage worker is not running.")

    def _next_course_question(
        self, state: AssessmentSessionState
    ) -> AssessmentQuestion | None:
        if state.active_question is not None:
            raise AssessmentError(
                "active_question_exists",
                "Complete the active question before generating another.",
                status_code=409,
            )
        if state.repeat_demo:
            state.active_attempt_count = 0
            state.active_retry_prompt = None
            if not state.question_queue or state.question_number >= self._question_limit(state):
                state.status = "complete"
                return None
            template = state.question_queue.pop(0)
            state.question_number += 1
            state.target_concept = template.concept_ids[0]
            state.current_difficulty = template.difficulty_level
            state.active_question = replace(template, status="active", presented_at=self._clock())
            state.status = "active"
            return state.active_question
        state.active_attempt_count = 0
        state.active_retry_prompt = None
        if state.question_number >= MAX_QUESTIONS_PER_ASSESSMENT:
            state.status = "complete"
            return None

        while state.question_queue:
            if self.assessment_store is None or state.question_bank_source_version is None:
                raise AssessmentError("assessment_storage_unavailable", "Cannot reserve a quiz question.", status_code=503)
            student_progress = self.assessment_store.student_progress(
                course_id=state.course_id,
                source_version=state.question_bank_source_version,
                student_id=state.user_id,
            )
            scored = sum(len(item["scores"]) for item in student_progress.values())
            if scored >= QUIZ_QUESTION_LIMIT:
                state.status = "complete"
                return None
            state.mastered_concepts.update(cid for cid, p in student_progress.items() if is_provisionally_mastered(p["scores"]))
            repeat_demo = state.repeat_demo
            excluded = (
                set()
                if repeat_demo
                else state.mastered_concepts | {cid for cid, p in student_progress.items() if p.get("additional_evidence")}
            )
            asked = {qid for p in student_progress.values() for qid in p["asked_question_ids"]}
            state.question_queue = [q for q in state.question_queue if q.concept_ids[0] not in excluded and q.question_id not in asked]
            if not state.question_queue:
                break

            names = {cid: name.casefold() for cid, name in state.course_concepts}
            used_names = {names[cid] for cid in student_progress if cid in names}
            candidates = {q.concept_ids[0] for q in state.question_queue}

            def priority(cid: str) -> tuple[int, bool, int, bytes]:
                p = student_progress.get(cid, {})
                seed = f"{state.question_bank_source_version}:{state.user_id}:{cid}"
                return (len(p.get("scores", [])), names[cid] in used_names, len(p.get("asked_question_ids", ())),
                        hashlib.sha256(seed.encode()).digest())

            concept_id = min(candidates, key=priority)
            template = min(
                (q for q in state.question_queue if q.concept_ids[0] == concept_id),
                key=lambda q: (abs(q.difficulty_level - state.current_difficulty), q.difficulty_level),
            )
            reserved = self.assessment_store.record_question_asked(
                course_id=state.course_id,
                source_version=state.question_bank_source_version,
                student_id=state.user_id,
                concept_id=concept_id,
                question_id=template.question_id,
                assessment_id=state.assessment_session_id,
                created_at=self._clock(),
                expected_presentations=None if concept_id in student_progress else 0,
            )
            if not reserved:
                # Another session reserved this topic or finalized evidence. Re-rank
                # from persistent state rather than taking the next item in file order.
                continue
            state.question_queue.remove(template)
            state.question_number = scored + 1
            state.target_concept = concept_id
            state.current_difficulty = template.difficulty_level
            state.active_question = replace(
                template,
                status="active",
                presented_at=self._clock(),
            )
            state.status = "active"
            self._event(
                state,
                "assessment_question_presented",
                {
                    "question": _public_question(state.active_question),
                    "question_number": state.question_number,
                    "question_limit": self._question_limit(state),
                },
            )
            return state.active_question

        state.status = "complete"
        return None

    def _generate_next_question(self, state: AssessmentSessionState) -> AssessmentQuestion:
        if state.active_question is not None:
            raise AssessmentError("active_question_exists", "Complete the active question before generating another.", status_code=409)
        index = self.indexes[state.course_id]
        passages = index.search(
            state.target_concept,
            top_k=4,
            document_types=set(NOTE_TYPES),
        )
        if not passages:
            state.status = "paused"
            self._event(state, "assessment_paused", {"reason": "insufficient_grounding"})
            raise AssessmentError(
                "insufficient_grounding",
                f"No lecture-note passage supports the selected concept: {state.target_concept}.",
            )
        if any(item.passage.document_type != "lecture_notes" for item in passages):
            raise AssessmentError("source_policy_violation", "Assessment grounding contained a disallowed source type.")
        state.question_number += 1
        question_type = state.allowed_question_types[
            (state.question_number - 1) % len(state.allowed_question_types)
        ]
        question = self._local_question(state, passages, question_type)
        state.active_question = replace(question, status="active", presented_at=self._clock())
        state.status = "active"
        self._event(
            state,
            "assessment_question_presented",
            {"question": _public_question(state.active_question)},
        )
        return state.active_question

    def _local_question(
        self,
        state: AssessmentSessionState,
        passages: tuple[RetrievedPassage, ...],
        question_type: str,
    ) -> AssessmentQuestion:
        primary = passages[0]
        source_text = primary.passage.text.strip()
        sentence = _sentence_for_difficulty(source_text, state.current_difficulty)
        terms = _keywords(source_text)[: max(3, min(8, 2 + state.current_difficulty))]
        choices: tuple[dict[str, str], ...] = ()
        if question_type == "true_false":
            prompt = f"True or false according to the lecture notes: {sentence}"
            answer_key: dict[str, Any] = {
                "correct_boolean": True,
                "required_elements": [sentence],
                "acceptable_equivalents": ["true", "t"],
            }
        elif question_type == "multiple_choice":
            alternatives = [_first_sentence(item.passage.text) for item in passages[1:4]]
            while len(alternatives) < 2:
                alternatives.append(
                    f"The lecture notes do not connect {state.target_concept} to any defined method."
                )
            options = [sentence, *alternatives[:3]]
            choices = tuple(
                {"choice_id": chr(65 + index), "content_latex": value}
                for index, value in enumerate(options)
            )
            prompt = f"Which statement is supported by the lecture notes about {state.target_concept}?"
            answer_key = {
                "correct_choice_ids": ["A"],
                "required_elements": [sentence],
                "acceptable_equivalents": [sentence],
            }
        else:
            instruction = {
                1: "State its basic definition or meaning.",
                2: "State the main idea and the relevant definition or method.",
                3: "Explain the method and describe when it applies.",
                4: "Explain the method, its conditions, and a meaningful connection to another idea in the notes.",
                5: "Analyze the method, its conditions, and a limitation or consequence supported by the notes.",
            }[state.current_difficulty]
            prompt = f"Using the course notes, explain {state.target_concept}. {instruction}"
            answer_key = {
                "expected_answer_latex": source_text,
                "required_elements": terms,
                "acceptable_equivalents": [],
            }
        dimensions = (
            ("concept", 0.35, True),
            ("method", 0.25, question_type == "open_ended"),
            ("execution", 0.25, False),
            ("communication", 0.15, False),
        )
        rubric = {
            "rubric_version": "assessment-rubric@0.1",
            "dimensions": [
                {
                    "dimension": name,
                    "weight": weight,
                    "criteria": f"Demonstrates {name} using the frozen answer key and lecture notes.",
                    "critical": critical,
                }
                for name, weight, critical in dimensions
            ],
        }
        grounding = tuple(_source_ref(item) for item in passages)
        question_id = self._id("assessment-question")
        return AssessmentQuestion(
            record_id=question_id,
            record_type="AssessmentQuestion",
            schema_version="0.1",
            created_at=self._clock(),
            producer="assessment",
            status="validated",
            correlation_id=state.correlation_id,
            assessment_question_id=question_id,
            assessment_session_id=state.assessment_session_id,
            question_id=question_id,
            attempt_id=self._id("attempt"),
            course_id=state.course_id,
            concept_ids=(state.target_concept,),
            objective_ids=(f"runtime-objective-{_slug(state.target_concept)}",),
            difficulty_level=state.current_difficulty,
            question_type=question_type,
            prompt_latex=prompt,
            choices=choices,
            answer_key=answer_key,
            rubric=rubric,
            grounding_refs=grounding,
            content_versions=tuple(dict.fromkeys(ref["content_version"] for ref in grounding)),
            retrieval_snapshot_id=state.retrieval_snapshot_id,
            expected_time_ms=120_000,
        )

    def _evaluate(
        self,
        state: AssessmentSessionState,
        question: AssessmentQuestion,
        evidence: StudentEvidence,
        response_time_ms: int | None,
        timing_quality: str,
    ) -> AssessmentEvaluation:
        response = evidence.confirmed_content or ""
        normalized = response.strip().lower()
        answer = question.answer_key
        source_label = (
            "course material"
            if any(ref.get("source_type") == "textbook" for ref in question.grounding_refs)
            else "lecture notes"
        )
        semantic = state.course_wide and question.question_type == "open_ended" and self.rubric_grader is not None
        if question.question_type == "true_false":
            expected = bool(answer["correct_boolean"])
            values_bool = {"true": True, "t": True, "yes": True, "false": False, "f": False, "no": False}
            choice = _stated_choice(normalized, tuple(values_bool))
            observed = values_bool.get(choice) if choice is not None else None
            base = 1.0 if observed is not None and observed == expected else 0.0
            correct = (f"The truth value matches the {source_label}.",) if base == 1 else ()
            incorrect = () if base == 1 else (f"The selected truth value does not match the {source_label}.",)
            if observed is None:
                incorrect = ("No explicit true/false answer was identified.",)
            partial: tuple[str, ...] = ()
            omitted: tuple[str, ...] = ()
        elif question.question_type == "multiple_choice":
            correct_ids = {value.lower() for value in answer["correct_choice_ids"]}
            choice = _stated_choice(normalized, tuple(c["choice_id"].lower() for c in question.choices))
            base = 1.0 if choice in correct_ids else 0.0
            correct = ("The selected option matches the course-grounded answer.",) if base == 1 else ()
            incorrect = () if base == 1 else ("The selected option is not the course-grounded answer.",)
            partial = ()
            omitted = ()
        elif semantic and self.rubric_grader is not None:
            try:
                judgment = self.rubric_grader.grade(
                    question, response, state.concept_scopes.get(question.concept_ids[0], "")
                )
            except SemanticCheckError as error:
                self._event(state, "assessment_grade_unavailable", {
                    "question_id": question.assessment_question_id, "reason": str(error),
                })
                raise AssessmentError(
                    "open_grade_unavailable", f"{error} No grade or attempt was recorded. You can retry the same answer.",
                    status_code=503,
                ) from error
            base = judgment.score
            correct, partial, incorrect, omitted = judgment.correct, judgment.partial, judgment.incorrect, judgment.omitted
        else:
            required = [term.lower() for term in answer.get("required_elements", [])]
            matched = [term for term in required if re.search(rf"\b{re.escape(term)}\b", normalized)]
            base = len(matched) / len(required) if required else 0.0
            correct = tuple(f"Included the key idea: {term}." for term in matched)
            missing = [term for term in required if term not in matched]
            incorrect = ()
            partial = ("The response contains some, but not all, course-grounded elements.",) if 0 < base < 1 else ()
            omitted = tuple(f"Missing the course-grounded element: {term}." for term in missing)
        communication = 1.0
        if question.question_type == "open_ended":
            communication = base if semantic else min(1.0, len(response.split()) / 20)
        values = {"concept": base, "method": base, "execution": base, "communication": communication}
        results: list[dict[str, Any]] = []
        total = 0.0
        for dimension in question.rubric["dimensions"]:
            name = dimension["dimension"]
            earned = round(values[name], 4)
            weight = float(dimension["weight"])
            total += earned * weight
            status = "correct" if earned >= 0.8 else "partial" if earned > 0 else "incorrect"
            results.append(
                {
                    "dimension": name,
                    "weight": weight,
                    "earned": earned,
                    "status": status,
                    "explanation": f"{name.title()} evidence was {status} against the frozen rubric.",
                    "grounding_refs": list(question.grounding_refs),
                }
            )
        score = round(total, 4)
        if score >= 0.8:
            summary = f"Your response is well supported by the {source_label}."
        elif score >= 0.5:
            summary = "Your response is partially correct; review the missing elements below."
        else:
            summary = f"Your response needs revision using the cited {source_label} passage."
        feedback = (
            f"{summary} Score: {score:.2f}. "
            + " ".join((*correct, *partial, *incorrect, *omitted))
        ).strip()
        evaluation = AssessmentEvaluation(
            record_id=self._id("evaluation"),
            record_type="AssessmentEvaluation",
            schema_version="0.1",
            created_at=self._clock(),
            producer="assessment",
            status="completed",
            correlation_id=state.correlation_id,
            evaluation_id="",
            assessment_session_id=state.assessment_session_id,
            assessment_question_id=question.assessment_question_id,
            question_id=question.question_id,
            attempt_id=question.attempt_id,
            evidence_id=evidence.evidence_id,
            correctness_score=score,
            dimension_results=tuple(results),
            correct_elements=correct,
            partial_elements=partial,
            incorrect_elements=incorrect,
            omitted_elements=omitted,
            feedback_latex=feedback,
            grounding_refs=question.grounding_refs,
            response_time_ms=response_time_ms,
            timing_quality=timing_quality,
            review_status="not_required",
            limitations=(("Local semantic comparison of the frozen rubric, not a formal mathematical proof."
                          if semantic else "Local deterministic evaluation against the frozen answer key."),),
            evaluator_version="local-semantic-rubric@1" if semantic else "assessment-evaluator@0.1",
        )
        return replace(evaluation, evaluation_id=evaluation.record_id)

    def _difficulty_decision(
        self,
        state: AssessmentSessionState,
        question: AssessmentQuestion,
        evaluation: AssessmentEvaluation,
        rating: QuestionRating,
    ) -> DifficultyDecision:
        score = evaluation.correctness_score or 0.0
        critical_incorrect = any(
            item["dimension"] in {"concept", "method"} and item["status"] == "incorrect"
            for item in evaluation.dimension_results
        )
        history = state.tutoring_history_signal
        prerequisite_gap = history.get("prerequisite_gap_active") is True
        help_level = history.get("recent_help_level")
        previous = state.current_difficulty
        timing = _timing_signal(
            evaluation.response_time_ms,
            evaluation.timing_quality,
            question.expected_time_ms,
        )
        slow_with_struggle = timing["relative_band"] == "slower" and score < 0.7
        strong_and_not_slow = score >= 0.8 and timing["relative_band"] != "slower"
        self_reported_easy_with_support = (
            score >= 0.65
            and rating.perceived_difficulty == "too_easy"
            and timing["relative_band"] != "slower"
        )
        if (
            score < 0.5
            or prerequisite_gap
            or rating.perceived_difficulty == "too_hard"
            or slow_with_struggle
        ):
            next_level = max(1, previous - 1)
            rationale = "Decrease one level to reinforce missing or difficult material."
        elif (
            (strong_and_not_slow or self_reported_easy_with_support)
            and not critical_incorrect
            and rating.perceived_difficulty != "too_hard"
            and (help_level is None or help_level <= 2)
        ):
            next_level = min(5, previous + 1)
            rationale = "Increase one level after a strong response without a critical gap."
        else:
            next_level = previous
            rationale = "Keep the current level and reinforce the target concept."
        missing = tuple(
            name
            for name, absent in (
                ("timing", evaluation.timing_quality != "valid"),
                ("tutoring_history", history.get("summary_ref") is None),
            )
            if absent
        )
        decision = DifficultyDecision(
            record_id=self._id("difficulty"),
            record_type="DifficultyDecision",
            schema_version="0.1",
            created_at=self._clock(),
            producer="assessment",
            status="completed" if not missing else "partial",
            correlation_id=state.correlation_id,
            difficulty_decision_id="",
            assessment_session_id=state.assessment_session_id,
            assessment_question_id=question.assessment_question_id,
            evaluation_id=evaluation.evaluation_id,
            previous_level=previous,
            next_level=next_level,
            correctness_signal={"score": score, "critical_dimension_incorrect": critical_incorrect},
            timing_signal=timing,
            student_rating=rating.perceived_difficulty,
            tutoring_history_signal=history,
            missing_signals=missing,
            rationale=rationale,
        )
        return replace(decision, difficulty_decision_id=decision.record_id)

    def _handoff_to_tutoring_engine(
        self,
        state: AssessmentSessionState,
        question: AssessmentQuestion,
        evaluation: AssessmentEvaluation,
        rating: QuestionRating,
        decision: DifficultyDecision,
    ) -> dict[str, Any]:
        """Publish facts; leave diagnosis and action selection to the Engine."""
        handoff = AssessmentEngineHandoff(
            handoff_id=self._id("assessment-handoff"),
            assessment_session_id=state.assessment_session_id,
            linked_tutoring_session_id=state.linked_tutoring_session_id,
            course_id=state.course_id,
            assessment_question_id=question.assessment_question_id,
            question_id=question.question_id,
            evidence_id=evaluation.evidence_id,
            evaluation_id=evaluation.evaluation_id,
            rating_id=rating.rating_id,
            difficulty_decision_id=decision.difficulty_decision_id,
            concept_ids=question.concept_ids,
            correctness_score=evaluation.correctness_score,
            dimension_results=evaluation.dimension_results,
            correct_elements=evaluation.correct_elements,
            partial_elements=evaluation.partial_elements,
            incorrect_elements=evaluation.incorrect_elements,
            omitted_elements=evaluation.omitted_elements,
            timing_quality=evaluation.timing_quality,
            student_rating=rating.perceived_difficulty,
            recommended_focus=_recommended_focus(evaluation),
            grounding_refs=evaluation.grounding_refs,
            created_at=self._clock(),
        )
        state.engine_handoffs.append(handoff)
        result: dict[str, Any] = {
            "handoff_id": handoff.handoff_id,
            "status": "pending_engine_integration",
            "linked_tutoring_session_id": handoff.linked_tutoring_session_id,
            "recommended_focus": handoff.recommended_focus,
            "tutoring_action_id": None,
            "tutoring_action_type": None,
        }
        if self.tutoring_engine_port is not None:
            try:
                action = self.tutoring_engine_port.record_assessment_result(handoff)
                result["status"] = "recorded"
                if action is not None:
                    result["status"] = "action_selected"
                    result["tutoring_action_id"] = action.action_id
                    result["tutoring_action_type"] = action.action_type
            except Exception as error:  # adapter failures must not lose the assessment
                result["status"] = "engine_handoff_failed"
                result["error_type"] = type(error).__name__
        self._event(state, "assessment_engine_handoff", result)
        return result

    def _question_limit(self, state: AssessmentSessionState) -> int:
        if state.repeat_demo:
            return REPEAT_DEMO_QUESTION_LIMIT
        return MAX_QUESTIONS_PER_ASSESSMENT

    def _state(self, assessment_id: str) -> AssessmentSessionState:
        state = self.sessions.get(assessment_id)
        if state is None:
            raise AssessmentError("assessment_not_found", f"Assessment session not found: {assessment_id}", status_code=404)
        return state

    def _session_record(self, state: AssessmentSessionState) -> dict[str, Any]:
        return {
            "record_id": state.assessment_session_id,
            "record_type": "AssessmentSession",
            "schema_version": "0.1",
            "created_at": state.created_at,
            "producer": "assessment",
            "status": state.status,
            "correlation_id": state.correlation_id,
            "assessment_session_id": state.assessment_session_id,
            "course_id": state.course_id,
            "session_id": state.session_id,
            "user_id": state.user_id,
            "allowed_question_types": list(state.allowed_question_types),
            "target_scope": {
                "scope_type": "concepts",
                "concept_ids": (
                    list(state.selected_concept_ids)
                    if state.selected_concept_ids is not None
                    else (
                        [concept_id for concept_id, _ in state.course_concepts]
                        if state.course_wide
                        else [state.target_concept]
                    )
                ),
                "objective_ids": [],
            },
            "current_difficulty": state.current_difficulty,
            "active_question_id": state.active_question.assessment_question_id
            if state.active_question
            else None,
            "completed_question_ids": [
                item.assessment_question_id for item in state.completed_questions
            ],
            "course_context_version": state.course_context_version,
            "retrieval_snapshot_id": state.retrieval_snapshot_id,
            "question_count_goal": (
                self._question_limit(state) if state.course_wide else None
            ),
            "paused_reason": None,
        }

    def _event(self, state: AssessmentSessionState, event: str, details: dict[str, Any]) -> None:
        row = {
            "created_at": self._clock(),
            "event": event,
            "assessment_session_id": state.assessment_session_id,
            "course_id": state.course_id,
            "status": state.status,
            "details": details,
        }
        state.activity.append(row)
        self.trace_store.write(state.session_id, row)


def _stated_choice(text: str, labels: tuple[str, ...]) -> str | None:
    """Keep the explicit selection when a typed or spoken answer also gives a reason."""
    alternatives = "|".join(re.escape(label) for label in sorted(labels, key=len, reverse=True))
    match = re.fullmatch(
        rf"(?:i think\s+)?(?:(?:the (?:correct )?answer is|it is|it's|i choose|i pick)\s+)?"
        rf"(?:(?:option|choice)\s+)?({alternatives})"
        r"(?:\s*$|\s*[,.:;!?，。；：！？-]\s*(.*)|\s+((?:because|since)\b.*))",
        text, re.DOTALL,
    )
    if not match:
        return None
    rest = (match[2] or match[3] or "").strip()
    if re.match(rf"(?:or\b|and\b|(?:{alternatives})(?:\s*$|\s+or\b))", rest):
        return None
    return match[1]


def _public_question(question: AssessmentQuestion | None) -> dict[str, Any] | None:
    if question is None:
        return None
    return {
        "assessment_question_id": question.assessment_question_id,
        "question_id": question.question_id,
        "question_type": question.question_type,
        "difficulty_level": question.difficulty_level,
        "prompt_latex": question.prompt_latex,
        **({"figure": question.figure} if question.figure else {}),
        "choices": list(question.choices),
        "concept_ids": list(question.concept_ids),
        "status": question.status,
    }


def _evaluation_dict(evaluation: AssessmentEvaluation) -> dict[str, Any]:
    result = asdict(evaluation)
    result["grounding_refs"] = list(evaluation.grounding_refs)
    return result


def _source_ref(item: RetrievedPassage) -> dict[str, Any]:
    passage = item.passage
    if passage.document_type != "lecture_notes":
        raise AssessmentError("source_policy_violation", "Assessment may only cite lecture notes in V1.")
    return {
        "passage_id": passage.passage_id,
        "document_id": passage.document_id,
        "filename": passage.filename,
        "source_type": passage.document_type,
        "content_version": passage.content_version,
        "page_number": passage.page_number,
        "line_start": passage.line_start,
        "line_end": passage.line_end,
        "highlight_url": item.highlight_url,
    }


def _elapsed(start: str | None, end: str) -> tuple[int | None, str]:
    if start is None:
        return None, "unknown"
    try:
        started = datetime.fromisoformat(start.replace("Z", "+00:00"))
        ended = datetime.fromisoformat(end.replace("Z", "+00:00"))
        value = max(0, round((ended - started).total_seconds() * 1000))
    except ValueError:
        return None, "unknown"
    return value, "valid"


def _timing_signal(value: int | None, quality: str, expected: int | None) -> dict[str, Any]:
    if quality != "valid" or value is None or expected is None:
        return {"quality": quality, "response_time_ms": value, "relative_band": "excluded"}
    band = "faster" if value < expected * 0.6 else "slower" if value > expected * 1.5 else "expected"
    return {"quality": quality, "response_time_ms": value, "relative_band": band}


def _keywords(text: str) -> list[str]:
    stop = {"about", "after", "before", "course", "from", "have", "into", "lecture", "notes", "that", "their", "there", "these", "this", "using", "which", "with"}
    values = [value.lower() for value in re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}", text)]
    return list(dict.fromkeys(value for value in values if value not in stop))


def _first_sentence(text: str) -> str:
    cleaned = " ".join(text.split())
    match = re.match(r"(.{1,500}?[.!?])(?:\s|$)", cleaned)
    return match.group(1) if match else cleaned[:500]


def _sentence_for_difficulty(text: str, level: int) -> str:
    cleaned = " ".join(text.split())
    sentences = [
        value.strip()
        for value in re.findall(r"[^.!?]{1,500}[.!?](?:\s|$)", cleaned)
        if value.strip()
    ]
    if not sentences:
        return _first_sentence(cleaned)
    return sentences[min(level - 1, len(sentences) - 1)]


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "concept"


def _evidence_status(scores: list[float], count: int) -> str:
    return evidence_status(scores[:count])


def _recommended_focus(evaluation: AssessmentEvaluation) -> str:
    """Name the weakest measured dimension without selecting a tutoring action."""
    if not evaluation.dimension_results:
        return "insufficient_evidence"
    priority = {"concept": 0, "method": 1, "execution": 2, "communication": 3}
    weakest = min(
        evaluation.dimension_results,
        key=lambda item: (float(item.get("earned", 0.0)), priority.get(str(item.get("dimension")), 99)),
    )
    return str(weakest.get("dimension", "insufficient_evidence"))


def _course_concepts(course: CourseWorkspace) -> tuple[tuple[str, str], ...]:
    context = course.course_context
    if not isinstance(context, dict):
        return ()
    return tuple(
        (item["id"], item["name"])
        for item in context.get("Concept", [])
        if isinstance(item, dict)
        and isinstance(item.get("id"), str)
        and isinstance(item.get("name"), str)
        and item["name"].strip()
    )
