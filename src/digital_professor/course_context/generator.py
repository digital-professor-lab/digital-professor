"""Generate a structured CourseContext from syllabus text using an LLM."""

from __future__ import annotations

import hashlib
import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from openai import AuthenticationError, PermissionDeniedError

_log = logging.getLogger(__name__)


_REPO_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_PROMPT_PATH = (
    _REPO_ROOT
    / "research/syllabus-understanding/design-example/syllabus-to-json-prompt.md"
)
_PIPELINE_PATH = str(
    _REPO_ROOT / "research/syllabus-understanding/course-context-pipeline"
)


def _ensure_pipeline_path() -> None:
    if _PIPELINE_PATH not in sys.path:
        sys.path.insert(0, _PIPELINE_PATH)


class CourseContextGenerationError(ValueError):
    pass


class CourseContextGenerator:
    """By-module LLM generation: outline + one call per module -> assembled CourseContext.

    Keeps every individual LLM response small so models with modest output caps
    (e.g. deepseek-chat ~8K tokens) never truncate mid-JSON.
    """

    def __init__(
        self,
        *,
        base_url: str | None,
        model: str,
        api_key: str,
        timeout: float = 120.0,
    ) -> None:
        self._base_url = base_url
        self._model = model
        self._api_key = api_key
        self._timeout = timeout

    def generate(
        self,
        syllabus_text: str,
        prompt_path: Path | None = None,
    ) -> dict[str, Any]:
        _ensure_pipeline_path()

        from course_context_pipeline.config import LLMConfig
        from course_context_pipeline.generate import GenerationError, read_prompt
        from course_context_pipeline.generate_by_module import (
            apply_cross_module_prerequisites,
            assemble,
            generate_cross_module_prerequisites,
            generate_module,
            generate_outline,
        )
        from course_context_pipeline.llm import LLMClient

        prompt = read_prompt(prompt_path or _DEFAULT_PROMPT_PATH)
        llm = LLMClient(
            LLMConfig(
                base_url=self._base_url or "https://api.openai.com/v1",
                model=self._model,
                api_key=self._api_key,
                timeout=self._timeout,
                json_mode=True,
                # Its client always sends a temperature; recent Claude models accept only 1.
                temperature=1.0 if "claude" in self._model.lower() else 0.2,
            )
        )

        _log.info("CourseContext: generating outline…")
        try:
            outline = generate_outline(syllabus_text, prompt, llm)
        except (AuthenticationError, PermissionDeniedError):
            raise
        except Exception as exc:
            raise CourseContextGenerationError(
                f"Outline generation failed: {exc}"
            ) from exc

        course = outline.get("Course") or {}
        modules = outline.get("Module") or []
        if not modules:
            raise CourseContextGenerationError("Outline produced no Module array")
        _log.info("CourseContext: outline done — %d module(s)", len(modules))

        total = len(modules)
        _log.info("CourseContext: generating %d module(s) in parallel…", total)

        def _run_module(idx: int, module: dict) -> tuple[int, dict]:
            mid = module.get("title", module.get("id"))
            _log.info("CourseContext: module %d/%d started — %s", idx, total, mid)
            last_exc: Exception = RuntimeError("unreachable")
            for attempt in range(3):
                try:
                    res = generate_module(syllabus_text, prompt, course, modules, module, [], llm)
                    res = _normalize_module_result(res, module)
                    _log.info("CourseContext: module %d/%d done — %s", idx, total, mid)
                    return idx, res
                except GenerationError as exc:
                    last_exc = exc
                    _log.warning(
                        "CourseContext: module %r attempt %d/3 failed — %s",
                        module.get("id"), attempt + 1, exc,
                    )
            raise last_exc

        results_by_index: dict[int, dict] = {}
        module_failures: list[str] = []
        with ThreadPoolExecutor(max_workers=min(3, total)) as executor:
            futures = {executor.submit(_run_module, i, m): m for i, m in enumerate(modules, 1)}
            for future in as_completed(futures):
                module = futures[future]
                try:
                    idx, res = future.result()
                    results_by_index[idx] = res
                except (AuthenticationError, PermissionDeniedError):
                    for pending in futures:
                        pending.cancel()
                    raise
                except Exception as exc:
                    module_id = module.get("id", "unknown-module")
                    module_failures.append(str(module_id))
                    _log.warning("Module %r failed: %s", module.get("id"), exc, exc_info=True)

        if module_failures:
            failed = ", ".join(sorted(module_failures))
            raise CourseContextGenerationError(
                f"Course Context generation failed for module(s): {failed}."
            )

        results = [results_by_index[i] for i in range(1, total + 1) if i in results_by_index]

        cc = assemble(outline, results)
        if not cc.get("Concept"):
            raise CourseContextGenerationError("Assembly produced no Concepts")
        _strip_dangling_prerequisites(cc)
        _strip_unknown_cc_fields(cc)

        _log.info("CourseContext: adding cross-module prerequisites…")
        try:
            updates = generate_cross_module_prerequisites(cc, prompt, llm)
            n = apply_cross_module_prerequisites(cc, updates)
            _log.info("CourseContext: cross-module prerequisites added for %d concept(s)", n)
        except (AuthenticationError, PermissionDeniedError):
            raise
        except Exception as exc:
            _log.warning("Cross-module prerequisites step failed (skipped): %s", exc)

        _log.info("CourseContext: done — %d concept(s) across %d module(s)", len(cc["Concept"]), len(modules))
        return cc


def _normalize_module_result(result: dict[str, Any], module: dict[str, Any]) -> dict[str, Any]:
    module_id = module.get("id")
    concepts = result.get("Concept")
    if not isinstance(module_id, str) or not module_id:
        raise CourseContextGenerationError("Course outline contains a module without an ID.")
    if not isinstance(concepts, list) or not concepts:
        raise CourseContextGenerationError(
            f"Module {module_id} did not produce any concepts."
        )

    id_map: dict[str, str] = {}
    seen_ids: set[str] = set()
    for concept in concepts:
        if not isinstance(concept, dict):
            raise CourseContextGenerationError(
                f"Module {module_id} produced a malformed concept."
            )
        original_id = concept.get("id")
        if not isinstance(original_id, str) or not original_id.strip():
            raise CourseContextGenerationError(
                f"Module {module_id} produced a concept without an ID."
            )
        slug = original_id.rsplit(".", 1)[-1].strip()
        if not slug:
            raise CourseContextGenerationError(
                f"Module {module_id} produced an invalid concept ID."
            )
        normalized_id = f"{module_id}.{slug}"
        if normalized_id in seen_ids:
            raise CourseContextGenerationError(
                f"Module {module_id} produced duplicate concept IDs."
            )
        seen_ids.add(normalized_id)
        id_map[original_id] = normalized_id
        concept["id"] = normalized_id
        concept["module_id"] = module_id

    for concept in concepts:
        prerequisites = concept.get("prerequisite_ids")
        if isinstance(prerequisites, list):
            concept["prerequisite_ids"] = [
                id_map.get(item, item) if isinstance(item, str) else item
                for item in prerequisites
            ]

    assumptions = result.get("assumptions")
    if isinstance(assumptions, list):
        for assumption in assumptions:
            if not isinstance(assumption, dict):
                continue
            if assumption.get("entity") == "Concept":
                assumption["id"] = id_map.get(assumption.get("id"), assumption.get("id"))
            elif assumption.get("entity") == "Module":
                assumption["id"] = module_id
    return result


def _strip_dangling_prerequisites(cc: dict) -> None:
    """Remove prerequisite_ids that don't point to an existing concept.

    With parallel module generation each call has no prior concept IDs, so the
    model guesses cross-module IDs from naming conventions and often gets the
    slug wrong. Strip the bad references; within-module prereqs are unaffected.
    """
    known = {c.get("id") for c in (cc.get("Concept") or []) if c.get("id")}
    for concept in (cc.get("Concept") or []):
        if not isinstance(concept, dict):
            continue
        prereqs = concept.get("prerequisite_ids") or []
        concept["prerequisite_ids"] = [p for p in prereqs if p in known]


_ALLOWED_FIELDS: dict[str, frozenset[str]] = {
    "Course": frozenset({"id", "title", "level", "assumed_background", "module_ids", "provenance"}),
    "Module": frozenset({"id", "course_id", "title", "goal", "concept_ids", "provenance"}),
    "Concept": frozenset({"id", "module_id", "name", "summary", "prerequisite_ids", "difficulty_notes", "provenance"}),
}


def _strip_unknown_cc_fields(cc: dict) -> None:
    """Remove any LLM-hallucinated extra fields from Course/Module/Concept records."""
    if isinstance(cc.get("Course"), dict):
        allowed = _ALLOWED_FIELDS["Course"]
        for k in list(cc["Course"]):
            if k not in allowed:
                _log.debug("Stripping unknown Course field %r", k)
                del cc["Course"][k]
    for record_type in ("Module", "Concept"):
        allowed = _ALLOWED_FIELDS[record_type]
        for rec in cc.get(record_type) or []:
            if not isinstance(rec, dict):
                continue
            for k in list(rec):
                if k not in allowed:
                    _log.debug("Stripping unknown %s field %r from %r", record_type, k, rec.get("id"))
                    del rec[k]


def validate_and_flag(cc: dict) -> tuple[str, dict | None]:
    """Validate a CourseContext dict and produce a review report.

    Returns (status, review_report):
      - ("validation_failed", None)   — structural errors; CC should not be used
      - ("review_required", report)   — valid but has AI-inferred fields to check
      - ("validated", report)         — valid with no flagged items
    """
    _ensure_pipeline_path()

    from course_context_pipeline.flag import flag  # noqa: PLC0415
    from course_context_pipeline.validate import error_messages, validate  # noqa: PLC0415

    findings = validate(cc)
    errors = error_messages(findings)
    if errors:
        _log.warning("CourseContext validation failed: %s", "; ".join(errors))
        return "validation_failed", None

    source_sha256 = hashlib.sha256(
        json.dumps(cc, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    review = flag(cc, source_sha256=source_sha256)
    has_items = (
        review["summary"]["check_first"] > 0
        or review["summary"]["global_notes"] > 0
    )
    return ("review_required" if has_items else "validated"), review
