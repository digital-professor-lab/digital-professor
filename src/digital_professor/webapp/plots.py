"""Plot numeric student work and describe only the submitted observations."""

from typing import Annotated, Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

router = APIRouter()
Coordinate = Annotated[float, Field(ge=-1e12, le=1e12, allow_inf_nan=False)]


class PlotRequest(BaseModel):
    kind: Literal["line", "scatter"] = "line"
    points: list[tuple[Coordinate, Coordinate]] = Field(min_length=2, max_length=250)


@router.post("/api/tools/plot")
def generate_plot(request: PlotRequest) -> dict:
    points = sorted(request.points)
    xs, ys = zip(*points)
    low, high = min(ys), max(ys)
    def scale(value, minimum, maximum):
        return (value - minimum) / (maximum - minimum) if maximum > minimum else 0.5

    pixels = [(40 + 410 * scale(x, xs[0], xs[-1]), 175 - 150 * scale(y, low, high)) for x, y in points]
    marks = "".join(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="3"/>' for x, y in pixels)
    line = ""
    if request.kind == "line":
        vertices = " ".join(f"{x:.2f},{y:.2f}" for x, y in pixels)
        line = f'<polyline points="{vertices}" fill="none" stroke="#146ca4"/>'
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 500 210">'
           f'<path d="M40 20V175H450" fill="none" stroke="#666"/>{line}{marks}'
           f'<text x="15" y="200">x: {xs[0]:g} to {xs[-1]:g}</text>'
           f'<text x="250" y="200">y: {low:g} to {high:g}</text></svg>')
    changes = {b > a for a, b in zip(ys, ys[1:]) if a != b}
    trend = ("Multiple y values share an x coordinate." if len(set(xs)) < len(xs)
             else "The plotted values are constant." if not changes
             else "The plotted values rise and fall." if len(changes) == 2
             else "The plotted values increase overall without decreasing." if True in changes
             else "The plotted values decrease overall without increasing.")
    return {"svg": svg, "interpretation": f"Across {len(points)} observations, y ranges from {low:g} to {high:g}. {trend}"}
