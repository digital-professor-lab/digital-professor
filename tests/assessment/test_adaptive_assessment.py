from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import os
from pathlib import Path
from threading import Barrier, Event
from types import SimpleNamespace

import pytest
from fastapi import BackgroundTasks
from fastapi.testclient import TestClient

from digital_professor.assessment import AssessmentError, AssessmentService
from digital_professor.assessment.coverage import CoverageCheckError, CoverageTarget, LocalCoverageChecker
from digital_professor.assessment.models import AdditionalCoverage
from digital_professor.assessment.semantic import LocalRubricGrader, SemanticCheckError
from digital_professor.assessment.question_bank import (
    QuestionBankGenerationError,
    build_question_bank,
)
from digital_professor.assessment.store import SQLiteAssessmentStore
from digital_professor.course_context.ingestion import DocumentIngestionService, SourceUpload
from digital_professor.retrieval.index import CourseRetrievalIndex
from digital_professor.runtime import DemoApplication, TimestampedTraceStore
from digital_professor.webapp.app import create_app


SYLLABUS = b"""110.108 Calculus I
Fall 2026
Course overview: Functions, derivatives, limits, and integrals.
"""

NOTES = b"""Calculus I Lecture Notes
Derivatives
The derivative measures the instantaneous rate of change of a function.
The chain rule differentiates a composition by multiplying the outer derivative by the inner derivative.
"""

TEXTBOOK = b"""Calculus I Textbook
Supplementary derivative examples use the same local rate-of-change convention.
"""


class _BankProvider:
    def __init__(
        self, *, unknown_source: bool = False, fenced_json: bool = False
    ) -> None:
        self.unknown_source = unknown_source
        self.fenced_json = fenced_json
        self.scopes: list[dict] = []
        self.system_prompts: list[str] = []
        self.json_mode_calls = 0

    def generate(self, *, system: str, messages: list[dict[str, str]]) -> SimpleNamespace:
        scope = json.loads(messages[0]["content"])
        self.scopes.append(scope)
        self.system_prompts.append(system)
        source_keys = [item["source_key"] for item in scope["sources"]]
        source_key = source_keys[0]
        if self.unknown_source:
            source_key = next(
                (key for key in ("S1", "S2", "S3", "S4") if key not in source_keys),
                "S4",
            )
        questions = [
            {
                "question_type": "multiple_choice",
                "difficulty_level": 2,
                "prompt_latex": "Which option describes the derivative?",
                "choices": [
                    {"choice_id": "A", "content_latex": "Instantaneous rate of change"},
                    {"choice_id": "B", "content_latex": "A fixed function value"},
                    {"choice_id": "C", "content_latex": "A constant interval"},
                ],
                "answer_key": {
                    "correct_choice_ids": ["A"],
                    "required_elements": ["instantaneous rate of change"],
                },
                "source_keys": [source_key],
            },
            {
                "question_type": "true_false",
                "difficulty_level": 2,
                "prompt_latex": "A derivative measures instantaneous rate of change.",
                "choices": [],
                "answer_key": {"correct_boolean": True},
                "source_keys": [source_key],
            },
            {
                "question_type": "open_ended",
                "difficulty_level": 3,
                "prompt_latex": "Explain the derivative.",
                "choices": [],
                "answer_key": {
                    "expected_answer_latex": "The derivative measures the instantaneous rate of change.",
                    "required_elements": ["derivative"],
                },
                "source_keys": [source_key],
            },
        ]
        text = json.dumps({"questions": questions})
        if self.fenced_json:
            text = f"```json\n{text}\n```"
        return SimpleNamespace(text=text)

    def generate_json(
        self, *, system: str, messages: list[dict[str, str]]
    ) -> SimpleNamespace:
        self.json_mode_calls += 1
        return self.generate(system=system, messages=messages)


class _FixedOutputProvider:
    def __init__(self, text: str) -> None:
        self.text = text

    def generate(self, *, system: str, messages: list[dict[str, str]]) -> SimpleNamespace:
        return SimpleNamespace(text=self.text)


def _workspace(concept_count: int = 1):
    note_text = NOTES.decode()
    concepts = []
    if concept_count > 1:
        words = [f"topic{index}" for index in range(concept_count)]
        note_text += "\n" + "\n".join(
            f"{word} is a foundational course concept with a clear definition."
            for word in words
        )
        concepts = [
            {
                "id": f"concept-{index}",
                "name": word,
                "module_id": "module-1",
                "summary": f"Understand {word} and its definition.",
                "prerequisite_ids": [],
                "difficulty_notes": [],
            }
            for index, word in enumerate(words)
        ]
    else:
        concepts = [
            {
                "id": "derivative",
                "name": "derivative",
                "module_id": "module-1",
                "summary": "Understand the instantaneous rate of change.",
                "prerequisite_ids": [],
                "difficulty_notes": [],
            }
        ]
    workspace = DocumentIngestionService().ingest_course(
        [
            SourceUpload("calculus_syllabus.txt", "text/plain", SYLLABUS),
            SourceUpload("calculus_lecture_notes.txt", "text/plain", note_text.encode()),
            SourceUpload("calculus_textbook.txt", "text/plain", TEXTBOOK),
        ]
    )
    context = {
        "course_context_schema_version": "0.1",
        "Course": {"title": "Calculus I", "level": "undergraduate"},
        "Module": [
            {
                "id": "module-1",
                "title": "Derivatives",
                "goal": "Explain the course concepts and their conditions.",
            }
        ],
        "Concept": concepts,
    }
    return replace(
        workspace,
        course_context=context,
        course_context_status="reviewed",
    )


def _service(tmp_path: Path, concept_count: int = 1):
    workspace = _workspace(concept_count)
    provider = _BankProvider()
    store = SQLiteAssessmentStore(tmp_path / "assessment.sqlite3")
    service = AssessmentService(
        {workspace.course_id: workspace},
        {workspace.course_id: CourseRetrievalIndex(workspace)},
        TimestampedTraceStore(tmp_path / "logs"),
        question_generation_provider=provider,
        assessment_store=store,
    )
    return service, workspace, provider, store


def test_generated_bank_is_note_first_and_rejects_untrusted_source_ids() -> None:
    workspace = _workspace()
    provider = _BankProvider()

    bank = build_question_bank(
        workspace,
        CourseRetrievalIndex(workspace),
        provider,
    )

    assert len(bank["questions"]) == 3
    assert bank["questions"][0]["grounding_refs"][0]["source_type"] == "lecture_notes"
    assert {item["question_type"] for item in bank["questions"]} == {
        "multiple_choice",
        "true_false",
        "open_ended",
    }
    assert "Lecture notes are authoritative" in provider.system_prompts[0]
    assert '"additionalProperties":false' in provider.system_prompts[0]
    assert any(item["source_type"] == "textbook" for item in provider.scopes[0]["sources"])
    assert "passage_id" not in provider.scopes[0]["sources"][0]
    assert provider.json_mode_calls == 1

    fenced_bank = build_question_bank(
        workspace,
        CourseRetrievalIndex(workspace),
        _BankProvider(fenced_json=True),
    )
    assert len(fenced_bank["questions"]) == 3

    invalid_provider = _BankProvider(unknown_source=True)
    with pytest.raises(QuestionBankGenerationError, match="unknown evidence source key"):
        build_question_bank(
            workspace,
            CourseRetrievalIndex(workspace),
            invalid_provider,
        )


def test_question_bank_reports_json_syntax_and_schema_failures_separately() -> None:
    workspace = _workspace()
    index = CourseRetrievalIndex(workspace)

    with pytest.raises(QuestionBankGenerationError, match="malformed JSON"):
        build_question_bank(workspace, index, _FixedOutputProvider("not JSON"))

    with pytest.raises(
        QuestionBankGenerationError,
        match=r"failed schema validation at \$\.questions",
    ):
        build_question_bank(
            workspace,
            index,
            _FixedOutputProvider(json.dumps({"questions": []})),
        )


def test_mastery_skips_remaining_questions_and_updates_cohort_store(tmp_path: Path) -> None:
    service, workspace, _, store = _service(tmp_path)
    bank_status = service.prepare_question_bank(workspace.course_id)
    assert bank_status["status"] == "ready"
    assert bank_status["question_count"] == 3

    started = service.start_course_assessment(
        course_id=workspace.course_id,
        student_id="student-01",
    )
    assessment_id = started["assessment_session_id"]
    assert started["question"]["question_type"] == "multiple_choice"
    presented = service.course_progress(assessment_id)["concepts"][0]
    assert presented["asked_question_count"] == 1
    assert presented["answered_question_count"] == 0
    assert presented["presented_without_score_count"] == 1

    first = service.submit_response(assessment_id, "A")
    first_concept = first["course_progress"]["concepts"][0]
    assert first_concept["evidence_status"] == "insufficient_evidence"
    assert first_concept["remaining_question_count"] == 2
    next_question = service.rate_and_continue(assessment_id, rating="just_right")
    assert next_question["question"]["question_type"] == "open_ended"

    second = service.submit_response(
        assessment_id, "The derivative measures rate of change."
    )
    second_concept = second["course_progress"]["concepts"][0]
    assert second_concept["evidence_status"] == "consistently_demonstrated"
    assert second_concept["remaining_question_count"] == 0

    completed = service.rate_and_continue(assessment_id, rating="just_right")
    assert completed["assessment_complete"] is True
    assert completed["summary"]["completed_question_count"] == 2
    assert completed["course_progress"]["concepts"][0]["skipped_as_mastered_count"] == 1
    assert service.cohort_summary(workspace.course_id)["concepts"][0]["provisionally_mastered"] == 1

    restored_store = SQLiteAssessmentStore(store.path)
    restored_service = AssessmentService(
        service.courses,
        service.indexes,
        TimestampedTraceStore(tmp_path / "restored-logs"),
        assessment_store=restored_store,
    )
    resumed = restored_service.start_course_assessment(
        course_id=workspace.course_id,
        student_id="student-01",
    )
    assert resumed["assessment_complete"] is True
    assert resumed["course_progress"]["concepts"][0]["evidence_status"] == "consistently_demonstrated"


def test_coursewide_wrong_answers_retry_twice_then_record_once_and_advance(
    tmp_path: Path,
) -> None:
    service, workspace, _, _ = _service(tmp_path)
    service.prepare_question_bank(workspace.course_id)
    started = service.start_course_assessment(
        course_id=workspace.course_id,
        student_id="student-retries",
    )
    assessment_id = started["assessment_session_id"]
    question_id = started["question"]["question_id"]

    first = service.submit_response(assessment_id, "B")
    assert first["retry_required"] is True
    assert first["attempt_number"] == 1
    assert first["max_attempts"] == 3
    assert "Instantaneous rate of change" not in first["retry_prompt"]
    snapshot = service.snapshot(assessment_id)
    assert snapshot["retry_required"] is True
    assert snapshot["attempt_number"] == 1
    assert snapshot["retry_prompt"] == first["retry_prompt"]
    first_retry_attempt_id = service.sessions[assessment_id].active_question.attempt_id

    second = service.submit_response(assessment_id, "B")
    assert second["retry_required"] is True
    assert second["attempt_number"] == 2
    assert service.sessions[assessment_id].active_question.attempt_id != first_retry_attempt_id

    third = service.submit_response(assessment_id, "B")
    assert third["retry_limit_reached"] is True
    assert third["assessment_complete"] is False
    assert third["question"]["question_id"] != question_id
    assert "A: Instantaneous rate of change" in third["final_feedback"]

    state = service.sessions[assessment_id]
    response_events = [
        item for item in state.activity if item["event"] == "assessment_response_received"
    ]
    assert [item["details"]["evidence_kind"] for item in response_events] == [
        "initial_attempt",
        "revision",
        "revision",
    ]
    turn_ids = [item["details"]["turn_id"] for item in response_events]
    assert len(turn_ids) == len(set(turn_ids)) == 3
    assert len(state.evaluations) == 1
    assert len(state.completed_questions) == 1
    assert state.ratings == []
    progress = third["course_progress"]["concepts"][0]
    assert progress["observation_count"] == 1
    assert progress["answered_question_count"] == 1


def test_correct_retry_is_recorded_once_and_then_uses_rating_flow(tmp_path: Path) -> None:
    service, workspace, _, _ = _service(tmp_path)
    service.prepare_question_bank(workspace.course_id)
    started = service.start_course_assessment(
        course_id=workspace.course_id,
        student_id="student-correct-retry",
    )
    assessment_id = started["assessment_session_id"]

    retry = service.submit_response(assessment_id, "B")
    assert retry["retry_required"] is True
    corrected = service.submit_response(assessment_id, "A")

    assert corrected["status"] == "awaiting_rating"
    assert "retry_required" not in corrected
    assert len(service.sessions[assessment_id].evaluations) == 1
    assert corrected["course_progress"]["concepts"][0]["observation_count"] == 1
    next_question = service.rate_and_continue(assessment_id, rating="just_right")
    assert next_question["question"] is not None


def test_presented_question_is_not_reissued_to_an_overlapping_session(tmp_path: Path) -> None:
    service, workspace, _, _ = _service(tmp_path)
    service.prepare_question_bank(workspace.course_id)

    first = service.start_course_assessment(
        course_id=workspace.course_id,
        student_id="student-overlap",
    )
    second = service.start_course_assessment(
        course_id=workspace.course_id,
        student_id="student-overlap",
    )

    assert first["question"]["question_id"] != second["question"]["question_id"]
    progress = second["course_progress"]["concepts"][0]
    assert progress["asked_question_count"] == 2
    assert progress["presented_without_score_count"] == 2
    assert progress["observation_count"] == 0


def test_invalid_provider_output_is_visible_and_never_uses_template_questions(
    tmp_path: Path,
) -> None:
    service, workspace, _, _ = _service(tmp_path)
    service.question_generation_provider = _BankProvider(unknown_source=True)

    failed = service.prepare_question_bank(workspace.course_id)

    assert failed["status"] == "failed"
    assert "unknown evidence source key" in failed["error"]
    with pytest.raises(AssessmentError, match="unknown evidence source key"):
        service.start_course_assessment(
            course_id=workspace.course_id,
            student_id="student-provider",
        )

    service.question_generation_provider = _BankProvider()
    retried = service.prepare_question_bank(workspace.course_id)
    assert retried["status"] == "ready"


def test_coursewide_repeat_demo_uses_twenty_calculation_questions(tmp_path: Path) -> None:
    service, workspace, _, _ = _service(tmp_path, concept_count=8)
    service.prepare_question_bank(workspace.course_id)

    started = service.start_course_assessment(
        course_id=workspace.course_id,
        student_id="student-repeat-demo",
        repeat_demo=True,
    )
    assert started["question_limit"] == 20

    assessment_id = started["assessment_session_id"]
    prompts = [started["question"]["prompt_latex"]]
    finished = None
    for _ in range(20):
        graded = service.submit_response(assessment_id, "A")
        assert graded["status"] == "awaiting_rating"
        finished = service.rate_and_continue(assessment_id, rating="just_right")
        if finished.get("assessment_complete"):
            break
        assert finished["question_limit"] == 20
        prompts.append(finished["question"]["prompt_latex"])

    assert finished is not None and finished["assessment_complete"] is True
    assert service.sessions[assessment_id].question_number == 20

    assert prompts[:5] == [
        r"Differentiate $\sin(x^2)$.",
        r"Differentiate $\ln(x^2)$.",
        r"Differentiate $\exp((\ln x)^3)$.",
        r"Differentiate $x^2\ln x$.",
        r"Differentiate $\dfrac{\ln x}{x}$.",
    ]
    assert len(prompts) == 20
    assert len(set(prompts)) == 20


def test_coursewide_assessment_stops_at_twenty_questions(tmp_path: Path) -> None:
    service, workspace, _, _ = _service(tmp_path, concept_count=8)
    assert service.prepare_question_bank(workspace.course_id)["question_count"] == 24
    started = service.start_course_assessment(
        course_id=workspace.course_id,
        student_id="student-limit",
    )
    assessment_id = started["assessment_session_id"]

    completion = None
    for _ in range(20):
        question = service.sessions[assessment_id].active_question
        assert question is not None
        wrong_answer = {
            "multiple_choice": "B",
            "true_false": "false",
            "open_ended": "unrelated response",
        }[question.question_type]
        result = service.submit_response(assessment_id, wrong_answer)
        while result.get("retry_required"):
            result = service.submit_response(assessment_id, wrong_answer)
        if result.get("retry_limit_reached"):
            completion = result
        else:
            completion = service.rate_and_continue(assessment_id, rating="just_right")
        if completion["assessment_complete"]:
            break

    assert completion is not None
    assert completion["assessment_complete"] is True
    assert service.sessions[assessment_id].question_number == 20
    assert completion["summary"]["completed_question_count"] == 20
    assert completion["summary"]["status"] == "completed"
    report = completion["course_progress"]["quiz_report"]
    assert completion["summary"]["quiz_report"] == report
    assert report["completed"] and report["scored_question_count"] == 20
    expected = sum(q["correctness_score"] for q in completion["summary"]["question_results"]) / 20
    assert report["overall_score"] == pytest.approx(expected, abs=0.00005)
    assert report["needs_reinforcement"] and not report["strengths"]
    again = service.start_course_assessment(course_id=workspace.course_id, student_id="student-limit")
    assert again["assessment_session_id"] is None and again["question"] is None
    assert again["course_progress"]["quiz_report"] == report


def test_quiz_grades_span_sessions_and_class_mean_counts_each_finisher_once(tmp_path: Path) -> None:
    service, workspace, _, store = _service(tmp_path, concept_count=9)
    course = workspace.course_id
    version = service.prepare_question_bank(course)["source_version"]
    bank = store.load_question_bank(course, version)
    assert bank is not None
    questions = bank["questions"]

    def seed(student: str, scores: list[float]) -> None:
        for i, score in enumerate(scores):
            fields = {
                "assessment_id": f"previous-{student}", "course_id": course,
                "source_version": version, "student_id": student, "concept_id": questions[i]["concept_id"],
                "question_id": questions[i]["question_id"], "created_at": f"2026-01-01T10:{i:02}:00Z",
            }
            assert store.record_question_asked(**fields)
            store.record_observation(**fields, evaluation_id=f"{student}-{i}", score=score)

    seed("student-first", [1.0] * 3 + [0.0] * 16)
    seed("student-second", [0.5] * 19)
    seed("student-third", [0.0] * 19)
    initial = service.cohort_summary(course)["quiz_results"]
    assert initial["completed_student_count"] == 0 and initial["average_score"] is None
    first = service.start_course_assessment(course_id=course, student_id="student-first")
    assert first["question_number"] == 20
    assert first["course_progress"]["quiz_report"]["overall_score"] is None
    overlap = service.start_course_assessment(course_id=course, student_id="student-first")

    def finish(start):
        question = start["question"]
        answer = {"multiple_choice": "A", "true_false": "true", "open_ended": "derivative " * 20}
        result = service.submit_response(start["assessment_session_id"], answer[question["question_type"]])
        assert result["assessment_complete"] and result["question"] is None
        assert "rating_options" not in result and result["evaluation"]["correctness_score"] == 1
        return result["course_progress"]["quiz_report"]

    first_report = finish(first)
    assert first_report["overall_score"] == 0.2
    assert first_report["strengths"] == ["topic0"] and "topic1" in first_report["needs_reinforcement"]
    assert first_report["unassessed_concept_count"] > 0
    closed = service.submit_response(overlap["assessment_session_id"], "B")
    assert closed["assessment_complete"] and "evaluation" not in closed and "retry_required" not in closed
    assert closed["course_progress"]["quiz_report"] == first_report
    assert service.cohort_summary(course)["quiz_results"]["average_score"] == 0.2
    for student, expected_score, expected_mean, count in [
        ("student-second", 0.525, 0.3625, 2), ("student-third", 0.05, 0.2583, 3)
    ]:
        current = service.start_course_assessment(course_id=course, student_id=student)
        assert finish(current)["overall_score"] == expected_score
        cohort = service.cohort_summary(course)
        assert cohort["quiz_results"]["completed_student_count"] == count
        assert cohort["quiz_results"]["average_score"] == expected_mean
        assert all(s not in json.dumps(cohort) for s in ("student-first", "student-second", "student-third"))
    topic0 = next(c for c in cohort["quiz_results"]["concepts"] if c["concept_name"] == "topic0")
    assert (topic0["strength_count"], topic0["mixed_count"], topic0["reinforcement_count"]) == (1, 1, 1)
    restored = AssessmentService(
        service.courses, service.indexes, service.trace_store, assessment_store=SQLiteAssessmentStore(store.path)
    )
    saved = restored.start_course_assessment(course_id=course, student_id="student-first")
    assert saved["assessment_session_id"] is None and not restored.sessions
    assert saved["course_progress"]["quiz_report"] == first_report


def _finish_course_quiz(service, course_id, student_id):
    started = service.start_course_assessment(course_id=course_id, student_id=student_id)
    sid = started["assessment_session_id"]
    asked = []
    while True:
        question = service.sessions[sid].active_question
        assert question is not None
        asked.append(question.concept_ids[0])
        assert len(asked) <= 20
        answer = {"multiple_choice": "A", "true_false": "true", "open_ended": "derivative " * 20}
        out = service.submit_response(sid, answer[question.question_type])
        if not out.get("assessment_complete"):
            out = service.rate_and_continue(sid, rating="just_right")
        if out["assessment_complete"]:
            return asked, out["course_progress"]


def test_twenty_distinct_targets_vary_by_student_without_altering_the_bank(tmp_path: Path) -> None:
    service, workspace, provider, store = _service(tmp_path, concept_count=26)
    cid = workspace.course_id
    version = service.prepare_question_bank(cid)["source_version"]
    frozen = store.load_question_bank(cid, version)

    left, first = _finish_course_quiz(service, cid, "student-breadth-left")
    right, second = _finish_course_quiz(service, cid, "student-breadth-right")

    assert len(set(left)) == len(set(right)) == 20
    assert set(left) != set(right)
    for progress in (first, second):
        report = progress["quiz_report"]
        assert report["covered_concept_count"] == report["direct_concept_count"] == 20
        assert len(report["first_positive_signals"]) == 20 and report["strengths"] == []
        assert report["unassessed_concept_count"] == 6 and report["overall_score"] == 1
    assert provider.json_mode_calls == 26 and store.load_question_bank(cid, version) == frozen


def test_explanation_on_retry_is_verified_ungraded_and_skipped_even_after_restart(tmp_path: Path, monkeypatch) -> None:
    service, workspace, _, store = _service(tmp_path, concept_count=21)
    cid, student = workspace.course_id, "student-extra"
    version = service.prepare_question_bank(cid)["source_version"]
    started = service.start_course_assessment(course_id=cid, student_id=student)
    sid = started["assessment_session_id"]
    first = started["question"]["concept_ids"][0]
    names = dict(service.sessions[sid].course_concepts)
    target_id, source_quote = next(
        (q.concept_ids[0], statement) for q in service.sessions[sid].question_queue
        if q.concept_ids[0] != first
        for statement in [f"{names[q.concept_ids[0]]} is a foundational course concept with a clear definition."]
        if any(statement in ref["text"][:1100] for ref in q.grounding_refs)
    )
    name = names[target_id]
    claim = f"The course builds on {name}, which has a precise definition."
    checker = LocalCoverageChecker("test")
    service.coverage_checker = checker
    calls = []

    def ask(instruction, data, schema):
        calls.append(data)
        if "topics" in data:
            assert name in data["topics"]
            return {"candidates": [name]}
        source = next(k for k, text in data["source_excerpts"].items() if source_quote in text)
        assertion = next(k for k, text in data["student_excerpts_in_order"].items() if claim == text)
        return {"student_excerpt": assertion, "source_excerpt": source,
                "comparison": "The same substantive claim.", "confidence": "high", "verdict": "demonstrated"}

    monkeypatch.setattr(checker, "_ask", ask)
    retry = service.submit_response(sid, "B. " + claim)
    assert retry["retry_required"] and not calls
    assert retry["course_progress"]["quiz_report"]["covered_concept_count"] == 0
    corrected = service.submit_response(sid, "A")
    assert corrected["evaluation"]["correctness_score"] == 1
    service.close()
    progress = service.course_progress(sid)
    report = progress["quiz_report"]
    assert report["scored_question_count"] == report["direct_concept_count"] == 1
    assert report["covered_concept_count"] == 2 and report["additional_concepts"] == [name]
    assert report["unassessed_concept_count"] == 19 and report["strengths"] == []
    concept = next(c for c in progress["concepts"] if c["concept_id"] == target_id)
    evidence = concept["additional_evidence"]
    assert concept["observation_count"] == concept["remaining_question_count"] == 0
    assert concept["average_score"] is None and concept["evidence_status"] == "insufficient_evidence"
    assert ("B. " + claim)[evidence["student_start"]:evidence["student_end"]] == claim
    assert evidence["citation"]["page_number"] == 1
    assert student not in json.dumps(calls) and sid not in json.dumps(calls)
    assert not store.record_question_asked(course_id=cid, source_version=version, student_id=student,
        concept_id=target_id, question_id="unused", assessment_id="stale-session", created_at="2026-02-01")
    service.end(sid)

    restored = AssessmentService(service.courses, service.indexes, service.trace_store, assessment_store=SQLiteAssessmentStore(store.path))
    rest, finished = _finish_course_quiz(restored, cid, student)
    assert len(rest) == 19 and len(set([first, *rest])) == 20 and target_id not in rest
    final = finished["quiz_report"]
    assert final["completed"] and final["overall_score"] == 1 and final["covered_concept_count"] == 21
    assert final["direct_concept_count"] == 20 and final["unassessed_concept_count"] == 0
    cohort = restored.cohort_summary(cid)
    indirect = next(c for c in cohort["quiz_results"]["concepts"] if c["concept_id"] == target_id)
    assert indirect["also_explained_count"] == 1 and indirect["strength_count"] == indirect["students_with_evidence"] == 0
    assert cohort["quiz_results"]["average_score"] == 1 and student not in json.dumps(cohort)
    other = restored.student_course_progress(cid, "student-other")
    assert other["quiz_report"]["covered_concept_count"] == 0


def test_semantic_skips_require_two_real_quotes_and_consistent_high_confidence(tmp_path: Path, monkeypatch) -> None:
    service, workspace, _, _ = _service(tmp_path)
    service.prepare_question_bank(workspace.course_id)
    started = service.start_course_assessment(course_id=workspace.course_id, student_id="student-check")
    question = service.sessions[started["assessment_session_id"]].active_question
    assert question is not None
    checker = LocalCoverageChecker("test")
    source = "The median is the central value of an ordered data set."
    claim = "I sort these numbers and pick the middle one."
    target = CoverageTarget("median", "Median", "Identify the median.", {"p1": source})
    result = {"student_excerpt": "A1.1", "source_excerpt": "S1.1",
              "comparison": "Same relationship.", "verdict": "demonstrated", "confidence": "high"}
    for override in [
        {"student_excerpt": "A1.9"}, {"source_excerpt": "S3.7"}, {"confidence": "uncertain"},
        {"student_excerpt": "A1.2"}, {"comparison": "The student reverses the stated relationship."},
    ]:
        def judge(instruction, data, schema):
            return {"candidates": list(data["topics"])} if "topics" in data else {**result, **override}
        monkeypatch.setattr(checker, "_ask", judge)
        assert not checker.check(question, "Derivative", {"example": claim + " " + question.prompt_latex}, [target])


def test_unavailable_semantic_checker_preserves_primary_score_and_does_not_skip(tmp_path: Path, monkeypatch) -> None:
    service, workspace, _, _ = _service(tmp_path, concept_count=3)
    service.prepare_question_bank(workspace.course_id)
    started = service.start_course_assessment(course_id=workspace.course_id, student_id="student-offline")
    checker = LocalCoverageChecker("test")
    service.coverage_checker = checker

    def unavailable(*args):
        raise CoverageCheckError("Local checker is offline.")

    monkeypatch.setattr(checker, "_ask", unavailable)
    out = service.submit_response(started["assessment_session_id"], "Option A, because a derivative measures a rate.")
    service.close()
    assert out["evaluation"]["correctness_score"] == 1 and out["status"] == "awaiting_rating"
    assert out["course_progress"]["quiz_report"]["additional_concepts"] == []
    assert "offline" in service.course_progress(started["assessment_session_id"])["coverage_notice"]


@pytest.mark.parametrize("final_answer", ["A", "B"])
def test_slow_extra_coverage_does_not_block_advancement_or_skip_a_reserved_topic(
    tmp_path: Path, monkeypatch, final_answer: str
) -> None:
    service, workspace, _, _ = _service(tmp_path, concept_count=3)
    service.prepare_question_bank(workspace.course_id)
    sid = service.start_course_assessment(course_id=workspace.course_id, student_id="student-race")["assessment_session_id"]
    checker = LocalCoverageChecker("test")
    service.coverage_checker = checker
    entered, release = Event(), Event()
    reserved = []

    def wait_for_result(question, primary, attempts, targets):
        entered.set()
        assert release.wait(5)
        target = next(t for t in targets if t.concept_id == reserved[0])
        return [AdditionalCoverage(target.concept_id, next(iter(attempts)), next(iter(target.passages)), (0, 4), (0, 5))]

    monkeypatch.setattr(checker, "check", wait_for_result)
    if final_answer == "B":
        for _ in range(2):
            assert service.submit_response(sid, "B")["retry_required"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        turn = pool.submit(service.submit_response, sid, f"{final_answer}. A derivative measures a rate.")
        try:
            assert entered.wait(5)
            result = turn.result(timeout=1)
            progress = result["course_progress"]
            assert progress["quiz_report"]["scored_question_count"] == 1
            assert progress["coverage_pending_count"] == 1 and not progress["quiz_report"]["additional_concepts"]
            if final_answer == "A":
                result = service.rate_and_continue(sid, rating="just_right")
            else:
                assert result["retry_limit_reached"]
            assert result["question_number"] == 2
            reserved.append(result["question"]["concept_ids"][0])
            service.end(sid)
        finally:
            release.set()
            service.close()
    after = service.course_progress(sid)
    assert after["coverage_pending_count"] == 0 and not after["quiz_report"]["additional_concepts"]
    assert after["quiz_report"]["scored_question_count"] == 1


def test_open_grading_accepts_evidenced_paraphrases_but_not_negated_keywords(tmp_path: Path, monkeypatch) -> None:
    service, workspace, _, _ = _service(tmp_path)
    service.prepare_question_bank(workspace.course_id)
    grader = LocalRubricGrader("test")
    service.rubric_grader = grader
    sid = service.start_course_assessment(course_id=workspace.course_id, student_id="student-meaning", starting_difficulty=3)["assessment_session_id"]
    question = service.sessions[sid].active_question
    assert question is not None and question.question_type == "open_ended"
    entered, release = Event(), Event()

    def offline(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        raise SemanticCheckError("Local model is offline.")

    monkeypatch.setattr(grader, "_request", offline)
    with ThreadPoolExecutor(max_workers=1) as pool:
        turn = pool.submit(service.submit_response, sid, "How quickly the function changes here.")
        try:
            assert entered.wait(5) and service.snapshot(sid)["answer_processing"]
            with pytest.raises(AssessmentError, match="Wait for the current"):
                service.submit_response(sid, "Another answer")
        finally:
            release.set()
        with pytest.raises(AssessmentError, match="No grade or attempt was recorded"):
            turn.result(timeout=1)
    assert not service.snapshot(sid)["answer_processing"]
    monkeypatch.setattr(grader, "_request", lambda *a, **k: {"1": {"quote": "never said", "meaning": "rate", "mark": "full"}})
    with pytest.raises(AssessmentError, match="substantiate"):
        service.submit_response(sid, "How quickly the function changes here.")
    assert service.sessions[sid].active_attempt_count == 0
    assert service.course_progress(sid)["quiz_report"]["scored_question_count"] == 0
    monkeypatch.setattr(grader, "_request", lambda *a, **k: {"1": {"quote": "not a rate", "meaning": "Opposite of derivative", "mark": "full"}})
    retry = service.submit_response(sid, "A derivative is not a rate.")
    assert retry["attempt_number"] == 1 and retry["evaluation"]["correctness_score"] == 0
    monkeypatch.setattr(grader, "_request", lambda *a, **k: {"1": {"quote": "How quickly the function changes", "meaning": "Derivative", "mark": "partial"}})
    corrected = service.submit_response(sid, "How quickly the function changes here.")
    assert corrected["status"] == "awaiting_rating" and corrected["evaluation"]["correctness_score"] == 1
    assert corrected["evaluation"]["evaluator_version"] == "local-semantic-rubric@1"
    assert corrected["course_progress"]["quiz_report"]["scored_question_count"] == 1


@pytest.mark.skipif(os.getenv("DP_TEST_LOCAL_RUBRIC") != "1", reason="Opt-in: requires loopback Ollama llama3.1:8b")
def test_real_local_grader_on_elastic_net_equivalents_and_reversed_claims(tmp_path: Path) -> None:
    service, workspace, _, _ = _service(tmp_path)
    service.prepare_question_bank(workspace.course_id)
    sid = service.start_course_assessment(course_id=workspace.course_id, student_id="student-rubric", starting_difficulty=3)["assessment_session_id"]
    question = service.sessions[sid].active_question
    assert question is not None
    question = replace(
        question, prompt_latex="Which penalties make up the elastic net, and how does it handle correlated features?",
        answer_key={"expected_answer_latex": "It combines the L1 and squared L2 penalties and stabilizes grouped features.",
                    "required_elements": ["L1 and squared L2 penalties", "stabilizes grouped features"]},
        grounding_refs=({"text": "Elastic net mixes lasso and ridge regularization. Similar predictors tend to be selected and shrunk together."},),
    )
    grader = LocalRubricGrader("llama3.1:8b")
    scope = "Elastic net balances sparsity and ridge stabilization, with a grouping effect for correlated predictors."
    for answer, expected in (
        ("The lasso term and the ridge term are combined. Highly correlated predictors tend to stay in the model together.", 1),
        ("It combines the L1 lasso penalty with the squared L2 ridge penalty.", 0.5),
        ("It uses neither lasso nor ridge. It always keeps exactly one predictor out of a correlated group.", 0),
    ):
        assert grader.grade(question, answer, scope).score == expected


def test_anonymous_student_id_rejects_email_style_identifier(tmp_path: Path) -> None:
    service, workspace, _, _ = _service(tmp_path)
    service.prepare_question_bank(workspace.course_id)

    with pytest.raises(AssessmentError, match="pseudonymous ID"):
        service.start_course_assessment(
            course_id=workspace.course_id,
            student_id="student@example.com",
        )


def test_adaptive_assessment_api_exposes_bank_progress_and_cohort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DP_ASSESSMENT_DB", str(tmp_path / "api-assessment.sqlite3"))
    workspace = _workspace()
    runtime = DemoApplication(trace_store=TimestampedTraceStore(tmp_path / "api-logs"))
    runtime.publish_course(workspace)
    app = create_app(runtime=runtime)
    app.state.assessment.question_generation_provider = _BankProvider()

    with TestClient(app) as client:
        bank = client.post(f"/api/courses/{workspace.course_id}/assessment-bank")
        assert bank.status_code == 200
        assert bank.json()["status"] == "ready"

        started = client.post(
            f"/api/courses/{workspace.course_id}/assessments",
            json={"student_id": "student-api"},
        )
        assert started.status_code == 200, started.text
        assessment_id = started.json()["assessment_session_id"]
        report_url = f"/api/courses/{workspace.course_id}/assessment-report"
        report = client.post(report_url, json={"student_id": "student-api"})
        assert report.status_code == 200 and report.json()["quiz_report"]["scored_question_count"] == 0

        answered = client.post(
            f"/api/assessments/{assessment_id}/responses",
            json={"response": "A"},
        )
        assert answered.status_code == 200, answered.text
        assert answered.json()["course_progress"]["concepts"][0]["observation_count"] == 1
        official = client.post(report_url, json={"student_id": "student-api"}).json()["quiz_report"]
        assert official["overall_score"] is None and official["scored_question_count"] == 1

        progress = client.get(f"/api/assessments/{assessment_id}/course-progress")
        assert progress.status_code == 200
        assert progress.json()["concepts"][0]["remaining_question_count"] == 2

        cohort = client.get(f"/api/courses/{workspace.course_id}/assessment-cohort")
        assert cohort.status_code == 200
        assert cohort.json()["student_count"] == 1


def test_class_activity_joins_resume_and_only_scores_its_own_students(tmp_path, monkeypatch):
    from uuid import uuid4

    monkeypatch.setenv("DP_ASSESSMENT_DB", str(tmp_path / "class.sqlite3"))
    workspace = _workspace()
    runtime = DemoApplication(trace_store=TimestampedTraceStore(tmp_path / "logs"))
    runtime.publish_course(workspace)
    app = create_app(runtime=runtime)
    app.state.assessment.question_generation_provider = _BankProvider()
    course = f"/api/courses/{workspace.course_id}"
    with TestClient(app) as client:
        assert client.post(course + "/class-activities").status_code == 409
        assert client.post(course + "/assessment-bank").json()["status"] == "ready"
        first, second = [client.post(course + "/class-activities").json()["id"] for _ in range(2)]
        activity = f"/api/class-activities/{first}"
        assert client.get(activity + "/qr").headers["content-type"] == "image/svg+xml"
        students = []
        for _ in range(2):
            url = activity + "/join?browser_id=" + str(uuid4())
            member = client.post(url).json()
            assert client.post(url).json() == member
            students.append(member["student_id"])
            started = client.post(course + "/assessments", json={"student_id": students[-1], "activity_id": first})
            session = started.json()["assessment_session_id"]
            assert client.post(f"/api/assessments/{session}/responses", json={"response": "A"}).status_code == 200
        assert len(set(students)) == 2
        results = client.get(activity + "/results").json()
        assert results["joined"] == results["topics"][0]["students"] == 2
        assert results["topics"][0]["mean_score"] == 1
        assert client.get(f"/api/class-activities/{second}/results").json() == {"joined": 0, "topics": []}
        assert client.post(course + "/assessments", json={"student_id": students[0], "activity_id": second}).status_code == 409


def test_shared_plot_tool_interprets_coordinates(tmp_path, monkeypatch):
    monkeypatch.setenv("DP_ASSESSMENT_DB", str(tmp_path / "plots.sqlite3"))
    with TestClient(create_app()) as client:
        for kind in ("line", "scatter"):
            out = client.post("/api/tools/plot", json={"kind": kind, "points": [[2,4],[0,0],[1,1]]}).json()
            assert out["svg"].count("<circle") == 3
            assert ("<polyline" in out["svg"]) == (kind == "line")
            assert "increase" in out["interpretation"]
        assert client.post("/api/tools/plot", json={"points": [[0, 1]]}).status_code == 422


def test_review_save_returns_before_generation_and_reuses_the_pending_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DP_ASSESSMENT_DB", str(tmp_path / "assessment.sqlite3"))
    workspace = replace(_workspace(2), course_context_status="review_required")
    cc = workspace.course_context
    assert cc is not None
    cc["course_context_schema_version"] = "1.0"
    cc["Course"].update(id="calc", assumed_background="Algebra", module_ids=["calc.rates"])
    for concept in cc["Concept"]:
        concept.update(id=f"calc.rates.{concept['id']}", module_id="calc.rates")
    cc["Module"][0].update(
        id="calc.rates", course_id="calc", concept_ids=[c["id"] for c in cc["Concept"]]
    )
    runtime = DemoApplication(trace_store=TimestampedTraceStore(tmp_path / "logs"))
    runtime.publish_course(workspace)
    app = create_app(runtime=runtime)
    provider = _BankProvider()
    app.state.assessment.question_generation_provider = provider
    queued = []
    monkeypatch.setattr(BackgroundTasks, "add_task", lambda self, task: queued.append(task))
    course = f"/api/courses/{workspace.course_id}"

    with TestClient(app) as client:
        assert client.get(f"{course}/assessment-bank").json()["status"] == "awaiting_course_context_review"
        invalid = {"entity": "Course", "id": "calc", "field": "module_ids", "value": ["absent"]}
        assert client.patch(f"{course}/course-context", json={"updates": [invalid]}).status_code == 422
        assert client.get(f"{course}/course-context").json()["status"] == "review_required"
        assert queued == []
        update = {"updates": [{"entity": "Course", "id": "calc", "field": "title", "value": "Reviewed calculus"}]}
        saved = client.patch(f"{course}/course-context", json=update).json()
        assert saved["status"] == "reviewed" and saved["course_context"]["Course"]["title"] == "Reviewed calculus"
        bank = saved["assessment_question_bank"]
        assert bank["status"] == "not_generated"
        assert client.get(f"{course}/assessment-bank").json()["status"] == "not_generated"
        # Trigger generation explicitly now that CC is reviewed
        gen = client.post(f"{course}/assessment-bank?background=true")
        assert gen.status_code == 202 and gen.json()["status"] == "generating"
        # Calling again while generating should reuse the existing job
        again = client.post(f"{course}/assessment-bank?background=true")
        assert again.status_code == 202 and again.json() == gen.json()
        assert client.post(f"{course}/assessments", json={"student_id": "student-wait"}).status_code == 409
        assert len(queued) == 1 and not provider.scopes

        observed = []
        both_started = Barrier(2)

        def generate(*, system, messages):
            observed.append(client.get(f"{course}/assessment-bank").json()["completed_concepts"])
            both_started.wait(timeout=5)
            return provider.generate(system=system, messages=messages)

        monkeypatch.setattr(provider, "generate_json", generate)
        queued.pop()()
        assert observed == [0, 0]
        ready = client.patch(f"{course}/course-context", json=update).json()["assessment_question_bank"]
        assert ready["status"] == "ready" and ready["question_count"] == 6
        assert ready["source_version"] == bank["source_version"] and queued == []


def test_republishing_does_not_expose_a_previous_versions_background_result(tmp_path: Path) -> None:
    service, workspace, _, _ = _service(tmp_path)
    jobs = []
    first = service.prepare_question_bank(workspace.course_id, schedule=jobs.append)
    assert workspace.course_context is not None
    context = {**workspace.course_context, "Course": {"title": "New edition"}}
    service.courses[workspace.course_id] = replace(workspace, course_context=context)
    service.question_generation_provider = _BankProvider(unknown_source=True)
    second = service.prepare_question_bank(workspace.course_id, schedule=jobs.append)
    assert first["source_version"] != second["source_version"]
    jobs[0]()
    assert service.question_bank_status(workspace.course_id) == second
    jobs[1]()
    failed = service.question_bank_status(workspace.course_id)
    assert failed["status"] == "failed" and "unknown evidence source key" in failed["error"]


def test_bad_json_retries_only_the_affected_concept(tmp_path: Path) -> None:
    service, workspace, _, _ = _service(tmp_path, concept_count=2)

    class FlakyProvider(_BankProvider):
        broken_calls = 0

        def generate_json(self, *, system: str, messages: list[dict[str, str]]) -> SimpleNamespace:
            if json.loads(messages[0]["content"])["concept_id"] == "concept-1":
                self.broken_calls += 1
                if self.broken_calls == 1:
                    return SimpleNamespace(text="", finish_reason="length")
            return self.generate(system=system, messages=messages)

    provider = FlakyProvider()
    service.question_generation_provider = provider
    ready = service.prepare_question_bank(workspace.course_id)
    assert ready["status"] == "ready" and ready["question_count"] == 6
    assert provider.broken_calls == 2 and len(provider.scopes) == 2


def test_failed_build_is_locked_but_validated_concepts_survive_restart(tmp_path: Path) -> None:
    service, workspace, _, store = _service(tmp_path, concept_count=3)

    class BadKnnProvider(_BankProvider):
        bad_calls = 0

        def generate_json(self, *, system: str, messages: list[dict[str, str]]) -> SimpleNamespace:
            if json.loads(messages[0]["content"])["concept_id"] == "concept-1":
                self.bad_calls += 1
                return SimpleNamespace(text="No JSON object here.")
            return self.generate(system=system, messages=messages)

    broken = BadKnnProvider()
    service.question_generation_provider = broken
    course_id = workspace.course_id
    failed = service.prepare_question_bank(course_id)
    assert failed["status"] == "failed" and failed["question_count"] == 0
    assert failed["completed_concepts"] == 2 and failed["total_concepts"] == 3
    assert "concept-1" in failed["error"] and broken.bad_calls == 2
    assert store.load_question_bank(course_id, failed["source_version"]) is None
    with pytest.raises(AssessmentError, match="malformed JSON"):
        service.start_course_assessment(course_id=course_id, student_id="student-locked")

    drafts = store.bank_checkpoints(course_id, failed["source_version"])
    assert workspace.course_context is not None
    edited = {**workspace.course_context, "Course": {"title": "Different scope"}}
    service.courses[course_id] = replace(workspace, course_context=edited)
    other_provider = _BankProvider()
    service.question_generation_provider = other_provider
    other = service.prepare_question_bank(course_id)
    assert other["source_version"] != failed["source_version"] and len(other_provider.scopes) == 3
    service.courses[course_id] = workspace
    fixed = _BankProvider()
    restarted = AssessmentService(
        service.courses, service.indexes, service.trace_store,
        assessment_store=SQLiteAssessmentStore(store.path), question_generation_provider=fixed,
    )
    ready = restarted.prepare_question_bank(course_id)
    assert [scope["concept_id"] for scope in fixed.scopes] == ["concept-1"]
    assert ready["status"] == "ready" and ready["question_count"] == 9
    assert ready["source_version"] == failed["source_version"]
    bank = store.load_question_bank(course_id, ready["source_version"])
    assert bank is not None
    for concept_id, questions in drafts.items():
        assert [q for q in bank["questions"] if q["concept_id"] == concept_id] == questions
    resumed = restarted.start_course_assessment(course_id=course_id, student_id="student-locked")
    assert resumed["question"]["concept_ids"] == ["concept-0"]


def test_scored_figure_reaches_student_and_bank_rejects_missing_visual(tmp_path, monkeypatch):
    monkeypatch.setitem(globals(), "NOTES", NOTES + b"\nTime (s),Position (m)\n0,0\n1,3\n2,6\n")
    service, workspace, provider, store = _service(tmp_path)
    figure = {"kind": "scatter", "x_label": "Time (s)", "y_label": "Position (m)",
              "points": [[0, 0], [1, 3], [2, 6]]}
    payload = json.loads(provider.generate(system="", messages=[{
        "content": json.dumps({"sources": [{"source_key": "S1"}]})
    }]).text)
    question = payload["questions"][0]
    question.update(prompt_latex="In the graph below, what does the slope represent?", figure_source="S1",
                    figure_basis="The derivative measures the instantaneous rate of change")
    service.question_generation_provider = _FixedOutputProvider(json.dumps(payload))
    cid = workspace.course_id
    version = service.prepare_question_bank(cid)["source_version"]
    saved = store.load_question_bank(cid, version)
    assert next(q for q in saved["questions"] if q["question_type"] == "multiple_choice")["figure"] == figure
    started = service.start_course_assessment(course_id=cid, student_id="student-figure-reader", starting_difficulty=2)
    visible = started["question"]
    assert visible["figure"] == figure and "answer_key" not in visible
    evaluated = service.submit_response(started["assessment_session_id"], "A")
    assert evaluated["evaluation"]["correctness_score"] == 1
    question["figure_basis"] = "unrelated rainfall in another course"
    with pytest.raises(QuestionBankGenerationError, match="supporting excerpt"):
        build_question_bank(workspace, CourseRetrievalIndex(workspace), _FixedOutputProvider(json.dumps(payload)))
    del question["figure_source"]
    with pytest.raises(QuestionBankGenerationError, match="supplies none"):
        build_question_bank(workspace, CourseRetrievalIndex(workspace), _FixedOutputProvider(json.dumps(payload)))
