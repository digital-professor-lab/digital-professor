"""Course-scoped lexical retrieval over normalized ingestion chunks."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from digital_professor.course_context.ingestion import CourseWorkspace, IngestedBlock


@dataclass(frozen=True, slots=True)
class RetrievedPassage:
    passage: IngestedBlock
    score: float
    highlight_url: str


# Multiplier applied to blocks whose concept_ids overlap the query concept_ids.
_CONCEPT_BOOST = 2.0


class CourseRetrievalIndex:
    """Course-scoped lexical retrieval index.

    A course-local graph links terms and tagged concepts to their source passages.
    Untagged passages remain searchable by their terms.
    """

    def __init__(self, workspace: CourseWorkspace) -> None:
        self.course_id = workspace.course_id
        # All blocks are indexed; in-scope blocks get a score boost in search().
        # A hard concept_ids gate was tried but excluded content the CC failed to
        # tag (e.g. section headings pypdf extracted in a format the regex missed).
        self._chunks = tuple(
            chunk
            for document in workspace.documents
            for chunk in document.chunks
        )
        self._terms = {chunk.passage_id: _terms(chunk.text) for chunk in self._chunks}
        self.term_passages: dict[str, set[int]] = {}
        self.concept_passages: dict[str, set[int]] = {}
        self.source_passages: dict[str, set[int]] = {}
        self.prerequisites = {
            concept["id"]: tuple(concept.get("prerequisite_ids") or ())
            for concept in (workspace.course_context or {}).get("Concept", [])
            if isinstance(concept, dict) and isinstance(concept.get("id"), str)
        }
        for index, chunk in enumerate(self._chunks):
            for term in self._terms[chunk.passage_id]:
                self.term_passages.setdefault(term, set()).add(index)
            for concept in chunk.concept_ids:
                self.concept_passages.setdefault(concept, set()).add(index)
            self.source_passages.setdefault(chunk.document_type, set()).add(index)

    def search(
        self,
        query: str,
        *,
        top_k: int = 4,
        concept_ids: tuple[str, ...] = (),
        document_types: set[str] | frozenset[str] | None = None,
        **turn_context: object,
    ) -> tuple[RetrievedPassage, ...]:
        """Search indexed blocks.

        When concept_ids are supplied (from the active QuestionSchema), blocks
        whose concept_ids overlap are boosted so the most relevant sections rank
        above lexically-similar but off-topic passages.

        ``turn_context`` (topic, concept names, turn identifiers) is what the Retrieval V1
        index needs to build a ``RetrievalRequest``; this keyword index ignores it.
        """

        wanted = _terms(query)
        if not wanted:
            return ()
        candidates = set().union(*(self.term_passages.get(t, ()) for t in wanted))
        if document_types is not None:
            candidates.intersection_update(set().union(*(self.source_passages.get(t, ()) for t in document_types)))
        boosted = set().union(*(self.concept_passages.get(c, ()) for c in concept_ids))
        related = set().union(*(self.concept_passages.get(parent, ())
                                for c in concept_ids for parent in self.prerequisites.get(c, ())))
        scored: list[tuple[float, IngestedBlock]] = []
        for index in candidates:
            chunk = self._chunks[index]
            overlap = wanted & self._terms[chunk.passage_id]
            if not overlap:
                continue
            score = len(overlap) / math.sqrt(max(1, len(self._terms[chunk.passage_id])))
            if index in boosted:
                score *= _CONCEPT_BOOST
            elif index in related:
                score *= 1.25
            scored.append((score, chunk))
        scored.sort(key=lambda item: (-item[0], item[1].passage_id))
        return tuple(
            RetrievedPassage(
                passage=chunk,
                score=round(score, 4),
                highlight_url=(
                    f"/api/courses/{self.course_id}/sources/{chunk.document_id}"
                    f"?page={chunk.page_number}&line_start={chunk.line_start}"
                    f"&line_end={chunk.line_end}"
                ),
            )
            for score, chunk in scored[:top_k]
        )


def _terms(text: str) -> set[str]:
    stop = {
        "about", "after", "again", "could", "from", "have", "into", "please",
        "should", "that", "their", "there", "these", "this", "what", "when",
        "where", "which", "with", "would", "your",
    }
    return {
        token
        for token in re.findall(r"[a-z0-9]+", text.lower())
        if len(token) > 2 and token not in stop
    }
