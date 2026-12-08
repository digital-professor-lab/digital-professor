"""Data shown to the student alongside a figure-reading question."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Axis = Annotated[str, Field(min_length=1, max_length=60)]
Coordinate = Annotated[float, Field(ge=-1e9, le=1e9, allow_inf_nan=False)]


class QuestionFigure(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["line", "scatter"]
    x_label: Axis
    y_label: Axis
    points: list[tuple[Coordinate, Coordinate]] = Field(min_length=2, max_length=32)
