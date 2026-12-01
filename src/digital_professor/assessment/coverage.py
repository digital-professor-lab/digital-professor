"""Verify additional (ungraded) concept coverage against frozen course passages."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from .models import AdditionalCoverage, AssessmentQuestion
from .semantic import LocalSemanticModel, SemanticCheckError, excerpt_spans, object_schema


_DISAGREEMENT = re.compile(
    r"\b(?:opposite|revers(?:al|e[ds]?)|contradict\w*|incorrect|unrelated|unsupported|insufficient|"
    r"no relationship|does not (?:demonstrate|explain|support|match)|not equivalent)\b", re.I
)
_HEDGED_OR_MENTIONED = re.compile(
    r"\b(?:I(?:'ve| have) (?:only |just )?heard (?:of|about)|I (?:only |just )?know (?:the name|the term)|"
    r"I (?:don't|do not) know|I(?:'m| am) (?:unsure|not sure))\b|我(?:只)?听说|我不确定|我不知道", re.I
)


class CoverageCheckError(SemanticCheckError):
    """No topics may be skipped on the basis of an unavailable or invalid check."""


@dataclass(frozen=True)
class CoverageTarget:
    concept_id: str
    name: str
    scope: str
    passages: dict[str, str]


def has_explanation(text: str) -> bool:
    return len(re.findall(r"\w+", text)) >= 4 or len(re.findall(r"[\u3400-\u9fff]", text)) >= 8


def _array(items: dict[str, Any], maximum: int) -> dict[str, Any]:
    return {"type": "array", "items": items, "maxItems": maximum}


class LocalCoverageChecker(LocalSemanticModel):
    """Two bounded, localhost-only decisions: nomination is never evidence by itself."""

    def check(
        self, question: AssessmentQuestion, primary_name: str,
        attempts: dict[str, str], targets: list[CoverageTarget],
    ) -> list[AdditionalCoverage]:
        if not targets or not any(has_explanation(text) for text in attempts.values()):
            return []
        if sum(map(len, attempts.values())) > 5000:
            raise CoverageCheckError("Explanation exceeds the local verification budget.")
        answers = {f"A{i}": (eid, text) for i, (eid, text) in enumerate(attempts.items(), 1)}
        displayed = [question.prompt_latex, *(c["content_latex"] for c in question.choices)]
        student_texts = {k: text for k, (_, text) in answers.items()}
        student_spans = {
            f"{k}.{i}": (eid, start, end, text[start:end]) for k, (eid, text) in answers.items()
            for i, (start, end) in enumerate(excerpt_spans(text), 1)
        }
        catalog: dict[str, list[CoverageTarget]] = {}
        for target in targets:
            if target.name.casefold() != primary_name.casefold():
                catalog.setdefault(target.name, []).append(target)
        if not catalog:
            return []
        menu = {name: " / ".join(c.scope[:80] for c in group) for name, group in catalog.items()}
        selected = self._ask(
            "Identify the one or two course topics best described by the learner's own explanation at the END "
            "of the input. Choose the most specific topic for each distinct assertion, not a general relative "
            "or a second name for the same topic. Recognize paraphrases, including across languages. "
            "For example, sorting and picking the middle observation explains Median. A topic name alone is not "
            "an explanation. Return the exact topic names, or an empty candidates array.",
            {"topics": menu, "student_attempts_in_order": student_texts},
            object_schema({"candidates": _array({"enum": list(catalog)}, 2)}),
        )["candidates"]
        matches = []
        for name in dict.fromkeys(selected):
            # Two modules can share a topic name. Credit only the scope whose
            # own frozen passage supports the learner's assertion.
            records = [(c, pid, text[:1600]) for c in catalog[name] for pid, text in c.passages.items()]
            words = set(re.findall(r"\w{3,}", " ".join(student_texts.values()).casefold()))
            records.sort(key=lambda r: len(words.intersection(re.findall(r"\w{3,}", r[2].casefold()))), reverse=True)
            sources = {f"S{i}": item for i, item in enumerate(records[:4], 1)}
            source_spans = {
                f"{k}.{i}": (c, pid, start, end, text[start:end]) for k, (c, pid, text) in sources.items()
                for i, (start, end) in enumerate(excerpt_spans(text), 1) if has_explanation(text[start:end])
            }
            if not source_spans:
                continue
            check = self._ask(
                "Check whether the learner independently explains the specified additional topic. Select the ID of "
                "the learner's substantive assertion and the ID of the passage excerpt supporting that assertion. "
                "Read their actual wording and compare their meanings. A correct paraphrase or concrete application IS demonstrated, high "
                "confidence, even without the topic's name. For example for descending order, 'put the biggest "
                "first and the smallest last' demonstrates 'sort from greatest to least'. A name, echoed option, "
                "unrelated source, uncertain claim or contradiction is NOT a demonstration. Check negations and later "
                "revisions. For missing evidence select none and not_demonstrated. In comparison state whether "
                "the relationship is the same, reversed, or missing. Only ONE substantive, correct relationship is "
                "needed, not the whole chapter. Keep comparison under 16 words. Do NOT judge the primary answer.",
                {"additional_topic": name, "source_excerpts": {s: span[-1] for s, span in source_spans.items()},
                 "course_scopes": {s: c.scope[:200] for s, (c, _, _) in sources.items()},
                 "student_excerpts_in_order": {a: span[-1] for a, span in student_spans.items()}},
                object_schema({
                    "student_excerpt": {"enum": ["none", *student_spans]},
                    "source_excerpt": {"enum": ["none", *source_spans]},
                    "comparison": {"type": "string", "maxLength": 180},
                    "verdict": {"enum": ["demonstrated", "not_demonstrated"]}, "confidence": {"enum": ["high", "uncertain"]},
                }),
            )
            # An affirmative label that disagrees with the checker's own comparison is not reliable.
            if (check["verdict"] != "demonstrated" or check["confidence"] != "high"
                    or _DISAGREEMENT.search(check["comparison"])):
                continue
            learner = student_spans.get(check["student_excerpt"])
            reference = source_spans.get(check["source_excerpt"])
            if not learner or not reference:
                continue
            eid, start, end, quote = learner
            target, passage_id, source_start, source_end, _ = reference
            if sum(passage_id in c.passages for c in catalog[name]) != 1:
                continue
            claim = re.sub(r"^(?:(?:option|choice)\s+)?(?:[a-z]|\d+|true|false)\s*[.:,;-]\s*", "", quote, flags=re.I)
            normalized = " ".join(claim.casefold().split()).strip(".!?。！？")
            echoed = any(normalized in " ".join(text.casefold().split()) for text in (*displayed, target.name))
            if has_explanation(claim) and not echoed and not _HEDGED_OR_MENTIONED.search(claim):
                matches.append(AdditionalCoverage(target.concept_id, eid, passage_id, (start, end), (source_start, source_end)))
        return matches
