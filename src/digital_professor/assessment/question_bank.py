"""Provider-generated, source-grounded assessment banks for published courses."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from itertools import islice
from typing import Any, Protocol
from uuid import uuid4

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from digital_professor.course_context.ingestion import CourseWorkspace
from digital_professor.retrieval.index import CourseRetrievalIndex, RetrievedPassage

from .store import SQLiteAssessmentStore
from digital_professor.plotting import from_text

QUESTION_TYPES = ("multiple_choice", "true_false", "open_ended")
_MAX_CONCURRENT_CONCEPTS = 3

_QUESTION_BANK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["questions"],
    "additionalProperties": False,
    "properties": {
        "questions": {
            "type": "array",
            "minItems": 3,
            "maxItems": 3,
            "items": {
                "type": "object",
                "required": [
                    "question_type",
                    "difficulty_level",
                    "prompt_latex",
                    "choices",
                    "answer_key",
                    "source_keys",
                ],
                "additionalProperties": False,
                "properties": {
                    "question_type": {"enum": list(QUESTION_TYPES)},
                    "figure_source": {"type": "string", "pattern": "^S[1-4]$"},
                    "figure_basis": {"type": "string", "minLength": 6, "maxLength": 1200},
                    "difficulty_level": {"type": "integer", "minimum": 1, "maximum": 5},
                    "prompt_latex": {"type": "string", "minLength": 1, "maxLength": 2000},
                    "choices": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["choice_id", "content_latex"],
                            "additionalProperties": False,
                            "properties": {
                                "choice_id": {"type": "string", "minLength": 1, "maxLength": 4},
                                "content_latex": {"type": "string", "minLength": 1, "maxLength": 1000},
                            },
                        },
                    },
                    "answer_key": {"type": "object"},
                    "source_keys": {
                        "type": "array",
                        "minItems": 1,
                        "uniqueItems": True,
                        "items": {"type": "string", "pattern": "^S[1-4]$"},
                    },
                },
            },
        }
    },
}

_JSON_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.IGNORECASE | re.DOTALL)
_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)


class QuestionGenerationProvider(Protocol):
    def generate(
        self, *, system: str, messages: list[dict[str, str]]
    ) -> Any: ...


class QuestionBankGenerationError(ValueError):
    """A provider response could not be safely turned into a frozen question bank."""


def build_question_bank(
    workspace: CourseWorkspace,
    index: CourseRetrievalIndex,
    provider: QuestionGenerationProvider | None,
    *,
    on_progress: Callable[[int], None] | None = None,
    checkpoint_store: SQLiteAssessmentStore | None = None,
    concept_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Generate three validated questions per supported Course Context concept.

    When *concept_ids* is given only those concepts are generated; existing
    checkpoints for other concepts are left untouched.
    """
    course_context = workspace.course_context
    if not isinstance(course_context, dict):
        raise QuestionBankGenerationError(
            "Course Context is required before generating the assessment bank."
        )
    concepts = [
        item
        for item in course_context.get("Concept", [])
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item.get("name")
        and (concept_ids is None or item["id"] in concept_ids)
    ]
    if not concepts:
        raise QuestionBankGenerationError(
            "Course Context contains no concepts for assessment."
        )

    version = course_source_version(workspace)
    modules = {
        item["id"]: item
        for item in course_context.get("Module", [])
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    all_concepts = {
        item["id"]: item
        for item in concepts
    }
    def generate(concept: dict[str, Any]) -> list[dict[str, Any]]:
        concept_id = concept["id"]
        module = modules.get(concept.get("module_id"), {})
        evidence = _evidence_for_concept(
            index,
            concept,
            module,
            all_concepts,
        )
        if not evidence:
            return []

        generated = _generate_concept_questions(
            provider,
            course_context=course_context,
            concept=concept,
            module=module,
            evidence=evidence,
        )
        evidence_by_id = {item["passage_id"]: item for item in evidence}
        questions = []
        for question in generated:
            source_refs = [
                evidence_by_id[passage_id]
                for passage_id in question["source_passage_ids"]
            ]
            question_id = (
                f"{course_id_safe(workspace.course_id)}."
                f"{_slug(concept_id)}."
                f"{question['question_type']}."
                f"{uuid4().hex[:12]}"
            )
            questions.append(
                {
                    "question_id": question_id,
                    "concept_id": concept_id,
                    "concept_name": concept["name"],
                    "objective_ids": _objective_ids(course_context, concept),
                    "question_type": question["question_type"],
                    "difficulty_level": question["difficulty_level"],
                    "prompt_latex": question["prompt_latex"].strip(),
                    **({"figure": question["figure"], "figure_basis": question["figure_basis"]} if "figure" in question else {}),
                    "choices": question["choices"],
                    "answer_key": question["answer_key"],
                    "rubric": _rubric(question["question_type"]),
                    "grounding_refs": source_refs,
                    "content_versions": list(
                        dict.fromkeys(ref["content_version"] for ref in source_refs)
                    ),
                    "expected_time_ms": 120_000,
                }
            )
        return questions

    by_concept = checkpoint_store.bank_checkpoints(workspace.course_id, version) if checkpoint_store else {}
    missing = (c for c in concepts if c["id"] not in by_concept)
    if on_progress:
        on_progress(len(by_concept))
    with ThreadPoolExecutor(max_workers=_MAX_CONCURRENT_CONCEPTS) as pool:
        pending = {pool.submit(generate, c): c["id"] for c in islice(missing, _MAX_CONCURRENT_CONCEPTS)}
        failure: BaseException | None = None
        while pending:
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                concept_id = pending.pop(future)
                error = future.exception()
                if error is not None:
                    failure = failure or error
                    continue
                validated = future.result()
                if checkpoint_store:
                    checkpoint_store.save_bank_checkpoint(workspace.course_id, version, concept_id, validated)
                by_concept[concept_id] = validated
                if on_progress:
                    on_progress(len(by_concept))
            # Stop issuing new calls after a failure, but save any successful calls already in flight.
            if failure is None:
                pending.update({pool.submit(generate, c): c["id"] for c in islice(missing, len(done))})
        if failure is not None:
            raise failure

    bank_questions: list[dict[str, Any]] = []
    bank_concepts: list[dict[str, Any]] = []
    unsupported: list[dict[str, str]] = []
    for concept in concepts:
        concept_id = concept["id"]
        questions = by_concept[concept_id]
        bank_questions.extend(questions)
        if not questions:
            unsupported.append({"concept_id": concept_id, "concept_name": concept["name"]})
        bank_concepts.append(
            {
                "concept_id": concept_id,
                "concept_name": concept["name"],
                "status": "supported" if questions else "unsupported",
                "question_ids": [q["question_id"] for q in questions],
            }
        )

    if not bank_questions:
        raise QuestionBankGenerationError(
            "No Course Context concepts have supporting lecture-note or textbook passages."
        )
    return {
        "course_id": workspace.course_id,
        "source_version": version,
        "generated_at": _now(),
        "concepts": bank_concepts,
        "unsupported_concepts": unsupported,
        "questions": bank_questions,
    }


def _evidence_for_concept(
    index: CourseRetrievalIndex,
    concept: dict[str, Any],
    module: dict[str, Any],
    concepts: Mapping[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    prerequisites = [
        concepts[item]["name"]
        for item in concept.get("prerequisite_ids", [])
        if item in concepts
    ]
    query = " ".join(
        value
        for value in (
            concept.get("name"),
            concept.get("summary"),
            module.get("goal"),
            *prerequisites,
        )
        if isinstance(value, str) and value.strip()
    )
    note_hits = index.search(
        query,
        top_k=3,
        concept_ids=(concept["id"],),
        document_types={"lecture_notes"},
    )
    textbook_hits = index.search(
        query,
        top_k=2,
        concept_ids=(concept["id"],),
        document_types={"textbook"},
    )
    ordered_hits = _dedupe_passages((*note_hits, *textbook_hits))[:4]
    return [_passage_dict(hit) for hit in ordered_hits]


def _generate_concept_questions(
    provider: QuestionGenerationProvider | None,
    *,
    course_context: dict[str, Any],
    concept: dict[str, Any],
    module: dict[str, Any],
    evidence: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    course = course_context.get("Course") or {}
    objectives = _learning_objectives(course_context, concept)
    source_ids = {
        f"S{index}": item["passage_id"]
        for index, item in enumerate(evidence, start=1)
    }
    scope = {
        "course_title": course.get("title"),
        "course_level": course.get("level"),
        "module_title": module.get("title"),
        "module_learning_goal": module.get("goal"),
        "concept_id": concept["id"],
        "concept_name": concept["name"],
        "concept_summary": concept.get("summary"),
        "prerequisites": [
            item
            for item in concept.get("prerequisite_ids", [])
            if isinstance(item, str)
        ],
        "learning_objectives": objectives,
        "difficulty_notes": concept.get("difficulty_notes", []),
        "sources": [
            {
                "source_key": f"S{index}",
                "source_type": item["source_type"],
                "page_number": item["page_number"],
                "line_start": item["line_start"],
                "line_end": item["line_end"],
                "text": item["text"],
            }
            for index, item in enumerate(evidence, start=1)
        ],
    }
    for source in scope["sources"]:
        if source["source_type"] == "lecture_notes":
            figure = from_text(source["text"])
            if figure:
                source["available_figure"] = figure.model_dump(mode="json")
    system = (
        "You create assessment questions for one specified course concept. "
        "Use only the supplied Course Context and evidence passages. Lecture notes are authoritative; "
        "textbooks may supplement them, but never override a conflicting lecture-note convention. "
        "Do not use course administration, grading, schedules, or unrelated syllabus details. "
        "Return only a JSON object with exactly three questions: one multiple_choice, one true_false, "
        "and one open_ended. Every answer key must be directly supported by the supplied passages. "
        "When a passage provides an available_figure relevant to the assigned concept, use it for "
        "a question that asks students to interpret the displayed data. Set figure_source to its source_key "
        "and figure_basis to the exact supporting excerpt. The app draws the provided axes and values. "
        "Write the answer key using those exact values. If none fits, omit both figure fields and ask "
        "a text question. Never invent data or reference an absent image. "
        "Include source_keys for the evidence that supports each question. Copy only these short keys "
        f"exactly as supplied: {', '.join(source_ids)}. Never invent or return passage IDs. "
        "For open-ended required_elements, use short exact phrases that a deterministic evaluator can match. "
        "The response must match this schema exactly; do not add fields. For multiple-choice questions, "
        "answer_key must include correct_choice_ids with exactly one choice ID. For true/false questions, "
        "answer_key must include correct_boolean. For open-ended questions, answer_key must include "
        "expected_answer_latex and a non-empty required_elements array."
        "\n\nRequired JSON Schema:\n"
        + json.dumps(_QUESTION_BANK_SCHEMA, ensure_ascii=False, separators=(",", ":"))
    )
    if provider is None:
        concept_name = concept["name"]
        summary = concept.get("summary") or f"The key idea is {concept_name}."
        source_keys = list(source_ids) or ["S1"]
        return [
            {
                "question_type": "multiple_choice",
                "difficulty_level": 2,
                "prompt_latex": f"Which statement best describes {concept_name}?",
                "choices": [
                    {"choice_id": "A", "content_latex": summary},
                    {"choice_id": "B", "content_latex": f"Memorize a formula for {concept_name} without explanation."},
                    {"choice_id": "C", "content_latex": f"Ignore the course evidence for {concept_name}."},
                    {"choice_id": "D", "content_latex": "Use an unrelated topic."},
                ],
                "answer_key": {"correct_choice_ids": ["A"]},
                "source_passage_ids": [source_ids[key] for key in source_keys[:1]],
            },
            {
                "question_type": "true_false",
                "difficulty_level": 2,
                "prompt_latex": f"True or false: {summary}",
                "choices": [
                    {"choice_id": "A", "content_latex": "True"},
                    {"choice_id": "B", "content_latex": "False"},
                ],
                "answer_key": {"correct_boolean": True},
                "source_passage_ids": [source_ids[key] for key in source_keys[:1]],
            },
            {
                "question_type": "open_ended",
                "difficulty_level": 3,
                "prompt_latex": f"Explain {concept_name} in your own words and give one course-grounded example.",
                "choices": [],
                "answer_key": {
                    "expected_answer_latex": summary,
                    "required_elements": [concept_name],
                },
                "source_passage_ids": [source_ids[key] for key in source_keys[:1]],
            },
        ]

    messages = [{"role": "user", "content": json.dumps(scope, ensure_ascii=False)}]
    structured_generate = getattr(provider, "generate_json", None)
    generate = structured_generate if callable(structured_generate) else provider.generate
    concept_id = concept["id"]
    for attempt in (1, 2):
        result = generate(system=system, messages=messages)
        finish = getattr(result, "finish_reason", None)
        if finish in {"refusal", "content_filter"}:
            raise QuestionBankGenerationError(f"The provider declined generation for concept {concept_id}.")
        try:
            return _validate_concept_output(getattr(result, "text", None), concept_id, source_ids, scope["sources"])
        except QuestionBankGenerationError as error:
            if attempt == 2:
                reason = f" Provider finish reason: {finish}." if finish else ""
                raise QuestionBankGenerationError(f"{error} Invalid output after two attempts.{reason}") from error
            system += (
                "\nThe previous response did not pass validation. Return only one complete JSON object "
                "with the required three questions. Start with { and end with }. Keep wording concise, "
                "omit commentary, and check the answer keys and source_keys against the schema."
            )
    raise AssertionError("Unreachable generation attempt")


def _validate_concept_output(
    text: object, concept_id: str, source_ids: dict[str, str], sources: list[dict]
) -> list[dict[str, Any]]:
    if not isinstance(text, str) or not text.strip():
        raise QuestionBankGenerationError(
            f"Question-bank provider returned no JSON content for concept {concept_id}."
        )
    try:
        response = _parse_json_object(text)
    except json.JSONDecodeError as error:
        raise QuestionBankGenerationError(
            f"Question-bank output for concept {concept_id} contained malformed JSON "
            f"({error.msg} at character {error.pos})."
        ) from error
    try:
        Draft202012Validator(_QUESTION_BANK_SCHEMA).validate(response)
    except ValidationError as error:
        error_path = "$" + "".join(
            f"[{part}]" if isinstance(part, int) else f".{part}"
            for part in error.absolute_path
        )
        raise QuestionBankGenerationError(
            f"Question-bank JSON for concept {concept_id} failed schema validation "
            f"at {error_path} ({error.validator})."
        ) from error

    questions = response["questions"]
    if {item["question_type"] for item in questions} != set(QUESTION_TYPES):
        raise QuestionBankGenerationError(
            f"Question-bank output for concept {concept_id} must contain each supported question type once."
        )
    for question in questions:
        if "figure_source" in question:
            key = question.pop("figure_source")
            source = next((s for s in sources if s["source_key"] == key), None)
            basis = question.get("figure_basis", "").strip()
            if (key not in question["source_keys"] or not source or not source.get("available_figure")
                    or len(basis) < 6 or basis not in source["text"]):
                raise QuestionBankGenerationError("Figure requires a supporting excerpt and plottable data from the cited lecture notes.")
            question["figure"] = source["available_figure"]
        elif re.search(r"\b(graph|figure|plot|chart|image)\s+(below|above|shown|provided|depicted)\b",
                       question["prompt_latex"], re.IGNORECASE):
            raise QuestionBankGenerationError("Question refers to a displayed figure but supplies none.")
        source_keys = question.pop("source_keys")
        unknown_keys = [key for key in source_keys if key not in source_ids]
        if unknown_keys:
            raise QuestionBankGenerationError(
                f"Question for concept {concept_id} refers to an unknown evidence source key."
            )
        question["source_passage_ids"] = [source_ids[key] for key in source_keys]
    allowed_sources = set(source_ids.values())
    for question in questions:
        _validate_question_answer_key(question, allowed_sources, concept_id)
    return questions


def _parse_json_object(text: str) -> dict[str, Any]:
    cleaned = _THINK_BLOCK.sub("", text).strip()
    fenced = _JSON_FENCE.search(cleaned)
    if fenced:
        cleaned = fenced.group(1).strip()
    start = cleaned.find("{")
    if start < 0:
        raise json.JSONDecodeError("No JSON object found in provider output.", cleaned, 0)
    value, _ = json.JSONDecoder(strict=False).raw_decode(cleaned, start)
    if not isinstance(value, dict):
        raise json.JSONDecodeError("Provider output must be a JSON object.", cleaned, start)
    return value


def _validate_question_answer_key(
    question: dict[str, Any],
    allowed_sources: set[str],
    concept_id: str,
) -> None:
    source_ids = question["source_passage_ids"]
    if not source_ids or any(source_id not in allowed_sources for source_id in source_ids):
        raise QuestionBankGenerationError(
            f"Question for concept {concept_id} refers to an unknown evidence passage."
        )
    if question["question_type"] == "multiple_choice":
        choices = question["choices"]
        answer = question["answer_key"]
        ids = [choice["choice_id"] for choice in choices]
        correct_ids = answer.get("correct_choice_ids")
        if (
            len(choices) < 3
            or len(choices) > 4
            or len(set(ids)) != len(ids)
            or not isinstance(correct_ids, list)
            or len(correct_ids) != 1
            or correct_ids[0] not in ids
        ):
            raise QuestionBankGenerationError(
                f"Multiple-choice answer key for concept {concept_id} is invalid."
            )
    elif question["question_type"] == "true_false":
        if type(question["answer_key"].get("correct_boolean")) is not bool:
            raise QuestionBankGenerationError(
                f"True/false answer key for concept {concept_id} is invalid."
            )
    else:
        required = question["answer_key"].get("required_elements")
        expected = question["answer_key"].get("expected_answer_latex")
        if (
            not isinstance(required, list)
            or not required
            or any(not isinstance(item, str) or not item.strip() for item in required)
            or not isinstance(expected, str)
            or not expected.strip()
        ):
            raise QuestionBankGenerationError(
                f"Open-ended answer key for concept {concept_id} is invalid."
            )


def _learning_objectives(
    course_context: dict[str, Any], concept: dict[str, Any]
) -> list[str]:
    concept_id = concept["id"]
    objectives: list[str] = []
    for item in course_context.get("LearningObjective", []):
        if not isinstance(item, dict):
            continue
        linked_ids = item.get("concept_ids") or [item.get("concept_id")]
        if concept_id in linked_ids and isinstance(item.get("text"), str):
            objectives.append(item["text"])
    if objectives:
        return objectives
    module = next(
        (
            item
            for item in course_context.get("Module", [])
            if isinstance(item, dict) and item.get("id") == concept.get("module_id")
        ),
        {},
    )
    return [
        value
        for value in (module.get("goal"), concept.get("summary"))
        if isinstance(value, str) and value.strip()
    ]


def _passage_dict(result: RetrievedPassage) -> dict[str, Any]:
    passage = result.passage
    return {
        "passage_id": passage.passage_id,
        "document_id": passage.document_id,
        "filename": passage.filename,
        "source_type": passage.document_type,
        "content_version": passage.content_version,
        "page_number": passage.page_number,
        "line_start": passage.line_start,
        "line_end": passage.line_end,
        "text": passage.text,
        "highlight_url": result.highlight_url,
    }


def _dedupe_passages(
    passages: tuple[RetrievedPassage, ...],
) -> list[RetrievedPassage]:
    result: list[RetrievedPassage] = []
    seen: set[str] = set()
    for item in passages:
        if item.passage.passage_id not in seen:
            result.append(item)
            seen.add(item.passage.passage_id)
    return result


def _objective_ids(course_context: dict[str, Any], concept: dict[str, Any]) -> tuple[str, ...]:
    concept_id = concept["id"]
    objective_ids = []
    for item in course_context.get("LearningObjective", []):
        if not isinstance(item, dict):
            continue
        linked_ids = item.get("concept_ids") or [item.get("concept_id")]
        if concept_id in linked_ids and isinstance(item.get("id"), str):
            objective_ids.append(item["id"])
    return tuple(objective_ids) or (concept_id,)


def _rubric(question_type: str) -> dict[str, Any]:
    dimensions = (
        ("concept", 0.35, True),
        ("method", 0.25, question_type == "open_ended"),
        ("execution", 0.25, False),
        ("communication", 0.15, False),
    )
    return {
        "rubric_version": "assessment-rubric@0.1",
        "dimensions": [
            {
                "dimension": name,
                "weight": weight,
                "criteria": f"Demonstrates {name} using the frozen answer key and retrieved course material.",
                "critical": critical,
            }
            for name, weight, critical in dimensions
        ],
    }


def course_source_version(workspace: CourseWorkspace) -> str:
    context = workspace.course_context or {}
    content = {
        "course_id": workspace.course_id,
        "course_context_schema_version": context.get("course_context_schema_version"),
        "course": context.get("Course"),
        "modules": context.get("Module"),
        "concepts": context.get("Concept"),
        "learning_objectives": context.get("LearningObjective"),
        "source_versions": sorted(
            (doc.document_type, doc.document_id, doc.content_version)
            for doc in workspace.documents
            if doc.document_type in {"lecture_notes", "textbook"}
        ),
    }
    serialized = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "concept"


def course_id_safe(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_.-]+", "-", value).strip("-") or "course"


def _now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
