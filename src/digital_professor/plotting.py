"""Construct figures from supplied numeric data or a bounded one-variable expression."""
from __future__ import annotations

import ast
import math
import operator
import re

from digital_professor.figures import QuestionFigure

_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_INTERVAL = re.compile(rf"\s+(?:from\s+({_NUMBER})\s+to\s+({_NUMBER})|on\s+\[\s*({_NUMBER})\s*,\s*({_NUMBER})\s*\])\s*[.?!]?$", re.I)
_PAIR = re.compile(rf"\(\s*({_NUMBER})\s*,\s*({_NUMBER})\s*\)")
_FUNCTIONS = {"sin": math.sin, "cos": math.cos, "tan": math.tan, "sqrt": math.sqrt,
              "ln": math.log, "log": math.log, "exp": math.exp, "abs": abs}
_OPERATORS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
              ast.Div: operator.truediv, ast.Pow: math.pow}


def _value(node, variable: str, x: float) -> float:
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return float(node.value)
    if isinstance(node, ast.Name):
        return {variable: x, "pi": math.pi, "e": math.e}[node.id]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        value = _value(node.operand, variable, x)
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
        return _OPERATORS[type(node.op)](_value(node.left, variable, x), _value(node.right, variable, x))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and len(node.args) == 1 and not node.keywords:
        return _FUNCTIONS[node.func.id](_value(node.args[0], variable, x))
    raise ValueError("Unsupported expression")


def function_figure(expression: str, domain: tuple[float, float]) -> QuestionFigure | None:
    if not 0 < len(expression) <= 160 or not -1e9 <= domain[0] < domain[1] <= 1e9:
        return None
    variable = "x"
    definition = re.fullmatch(r"\s*([A-Za-z](?:\(([a-z])\))?)\s*=\s*(.+)", expression)
    if definition:
        expression = definition[3]
        variable = definition[2] or variable
    label = expression.strip()
    formula = label.replace("^", "**").replace("−", "-").replace("²", "**2").replace("³", "**3")
    formula = re.sub(r"\\(sin|cos|tan|sqrt|exp|ln|log|pi)\b", r"\1", formula)
    formula = formula.replace(r"\cdot", "*").replace(r"\times", "*").replace("{", "(").replace("}", ")")
    formula = re.sub(r"\\frac\(([^()]*)\)\(([^()]*)\)", r"((\1)/(\2))", formula)
    formula = re.sub(r"(\d|\))(?!(?:[eE][-+]?\d))(?=[A-Za-z(])", r"\1*", formula)
    try:
        tree = ast.parse(formula, mode="eval").body
        nodes = list(ast.walk(tree))
        if len(nodes) > 64 or len(label) > 60:
            return None
        names = {n.id for n in nodes if isinstance(n, ast.Name)} - _FUNCTIONS.keys() - {"e", "pi"}
        if names and not (definition and definition[2]):
            if len(names) != 1 or not re.fullmatch(r"[A-Za-z]", next(iter(names))):
                return None
            variable = next(iter(names))
        if definition and definition[1] == variable:
            return None
        xs = [domain[0] + (domain[1] - domain[0]) * i / 30 for i in range(31)]
        points = []
        for x in xs:
            try:
                y = _value(tree, variable, x)
                if math.isfinite(y) and abs(y) <= 1e9:
                    points.append((x, y))
            except (ArithmeticError, ValueError):
                continue
        if len(points) < 2:
            return None
        # Do not connect samples across potential poles or undefined parts of the domain.
        interrupted = len(points) != len(xs) or any(isinstance(n, ast.Div) for n in nodes) or "tan(" in formula or "**-" in formula
        return QuestionFigure(kind="scatter" if interrupted else "line", x_label=variable, y_label=label, points=points)
    except (SyntaxError, ValueError, KeyError, OverflowError):
        return None


def from_text(text: str, *, command: bool = False) -> QuestionFigure | None:
    """Read a table, explicit point list or equation from a submission or cited passage."""
    text = text.strip()
    if command:
        text = re.sub(r"^.*?\b(?:plot|graph|scatterplot|chart|visualize)\s*(?:of\s+)?", "", text, count=1, flags=re.I)
    domain = (-5., 5.)
    interval = _INTERVAL.search(text)
    if interval:
        domain = tuple(float(v) for v in interval.groups() if v is not None)
        text = text[:interval.start()].strip()
    for line in text.splitlines():
        pairs = list(_PAIR.finditer(line))
        if len(pairs) >= 2 and all(re.fullmatch(r"[\s,;]*(?:and\s*)?", line[a.end():b.start()]) for a, b in zip(pairs, pairs[1:])):
            try:
                return QuestionFigure(kind="scatter", x_label="x", y_label="y",
                                      points=[(float(p[1]), float(p[2])) for p in pairs])
            except ValueError:
                return None
    table = _table(text)
    if table:
        return table
    for line in text.splitlines():
        for candidate in [*re.findall(r"\$([^$\n]+)\$", line), line]:
            candidate = candidate.strip().strip("`$").rstrip("?.;,").strip()
            assignment = re.search(r"\b[A-Za-z](?:\([a-z]\))?\s*=\s*.+", candidate)
            if assignment:
                candidate = assignment.group()
            elif not command:
                continue
            figure = function_figure(candidate, domain)
            if figure:
                return figure
    return None


def _table(text: str):
    """Read two numeric columns with their actual header, stopping at the end of that table."""
    lines = text.splitlines()
    for i, header in enumerate(lines):
        for delimiter in ("|", "\t", ","):
            cells = [v.strip() for v in header.strip().strip("|").split(delimiter)]
            if len(cells) != 2 or not all(re.search(r"[^\W\d_]", v) for v in cells):
                continue
            rows = []
            for row in lines[i + 1:]:
                values = row.strip().strip("|").split(delimiter)
                if len(values) == 2 and all(re.fullmatch(r"\s*:?-+:?\s*", v) for v in values) and not rows:
                    continue
                if len(values) != 2:
                    break
                try:
                    rows.append([float(v) for v in values])
                except ValueError:
                    break
            if len(rows) >= 2:
                try:
                    return QuestionFigure(kind="scatter", x_label=cells[0], y_label=cells[1], points=rows)
                except ValueError:
                    continue
    return None
