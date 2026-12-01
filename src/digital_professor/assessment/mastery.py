"""Shared provisional mastery labels for assessment and cohort reporting."""

from __future__ import annotations

from collections.abc import Sequence
from math import fsum


QUIZ_QUESTION_LIMIT = 20
MIN_MASTERY_OBSERVATIONS = 2
MASTERY_AVERAGE_THRESHOLD = 0.8
MASTERY_MINIMUM_THRESHOLD = 0.65
REINFORCEMENT_AVERAGE_THRESHOLD = 0.5


def evidence_status(scores: Sequence[float]) -> str:
    if len(scores) < MIN_MASTERY_OBSERVATIONS:
        return "insufficient_evidence"
    average = sum(scores) / len(scores)
    if average >= MASTERY_AVERAGE_THRESHOLD and min(scores) >= MASTERY_MINIMUM_THRESHOLD:
        return "consistently_demonstrated"
    if average < REINFORCEMENT_AVERAGE_THRESHOLD:
        return "needs_reinforcement"
    return "mixed"


def is_provisionally_mastered(scores: Sequence[float]) -> bool:
    return evidence_status(scores) == "consistently_demonstrated"


def final_quiz_score(scores: Sequence[float]) -> float | None:
    """Only a full quiz has an official grade; retries are not separate scores."""
    return round(fsum(scores) / QUIZ_QUESTION_LIMIT, 4) if len(scores) == QUIZ_QUESTION_LIMIT else None
