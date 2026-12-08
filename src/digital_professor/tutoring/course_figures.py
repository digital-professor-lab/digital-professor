"""Build a visual aid for a requested tutoring turn from its retrieved lecture notes."""
from __future__ import annotations

import re
from dataclasses import dataclass

from digital_professor.figures import QuestionFigure
from digital_professor.plotting import from_text
from digital_professor.retrieval.index import RetrievedPassage

_VISUAL = re.compile(r"\b(graph|plot|chart|scatterplot|figure|visuali[sz](?:e|ation))\b", re.I)
_REQUEST = re.compile(r"\b(show|draw|give|create|generate|use|illustrate|sketch|visuali[sz]e|see|interpret|read|explain)\b", re.I)
_STOP = set(
    "about and based between can chart compare comparing could course create data display does draw "
    "example explain figure for from give graph graphing help how illustrate interpret its lecture "
    "like material notes our please plot read relationship show sketch table that the these this "
    "those two understand uploaded using visualise visualize what with would".split()
)


def wants_course_figure(text: str) -> bool:
    if re.search(r"\b(?:(?:attached|uploaded) (?:image|figure|plot|graph)|(?:without|no) (?:a )?(?:graph|plot)|don't plot|do not plot)\b", text, re.I):
        return False
    return bool(_VISUAL.search(text) and (_REQUEST.search(text) or re.search(r"(?:^|\b(?:you|please|to))\s*(plot|graph)\s+", text, re.I)))


@dataclass
class CourseFigure:
    figure: QuestionFigure
    passage: RetrievedPassage | None


def build_course_figure(request: str, topic: str, passages):
    figure = from_text(request, command=True)
    if figure:
        return CourseFigure(figure, None)
    if "=" in request:
        # An unsupported student formula must never be replaced by another one from the notes.
        return None
    words = set(re.findall(r"[^\W\d_]{3,}", request.lower())) - _STOP
    if not words or words <= {"equation", "function", "again", "above"}:
        figure = from_text(topic, command=True)
        if figure:
            return CourseFigure(figure, None)
        words = set(re.findall(r"[^\W\d_]{3,}", topic.lower())) - _STOP
    for item in passages:
        if item.passage.document_type != "lecture_notes":
            continue
        if words.intersection(re.findall(r"[^\W\d_]{3,}", item.passage.text.lower())):
            figure = from_text(item.passage.text)
            if figure:
                return CourseFigure(figure, item)
    return None
