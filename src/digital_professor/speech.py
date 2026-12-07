"""Speech for the demo's elementary calculus notation, not a general TeX parser.

Keep the browser's ``toTavusSpeech`` implementation in step with this reader.
Only notation is rewritten: generated speech can safely pass through it again.
"""

from __future__ import annotations

import re


_FUNCTIONS = {
    "sin": "sine", "cos": "cosine", "tan": "tangent",
    "sec": "secant", "csc": "cosecant", "cot": "cotangent",
    "arcsin": "arc sine", "arccos": "arc cosine", "arctan": "arc tangent",
    "ln": "natural log", "log": "log", "exp": "exponential",
}
_SYMBOLS = {
    "pi": "pi", "theta": "theta", "alpha": "alpha", "beta": "beta",
    "gamma": "gamma", "delta": "delta", "mp": "minus or plus",
    "infty": "infinity", "cdot": "times", "times": "times",
    "div": "divided by", "pm": "plus or minus", "le": "less than or equal to",
    "leq": "less than or equal to", "ge": "greater than or equal to",
    "geq": "greater than or equal to", "ne": "not equal to", "neq": "not equal to",
}
_OPERATORS = {
    "+": "plus", "=": "equals", "*": "times", "×": "times",
    "÷": "divided by", "≤": "less than or equal to", "≥": "greater than or equal to",
    "≠": "not equal to", "<": "less than", ">": "greater than",
}
_TOKEN = re.compile(r"\$\$?|\\[a-zA-Z]+|\\.|[a-zA-Z]+|\d+(?:\.\d+)?|\s+|.", re.S)


def _clean(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return re.sub(r"\s+([.,;:!?])", r"\1", text)


class _Reader:
    def __init__(self, text: str, math: bool = False):
        self.tokens = _TOKEN.findall(text)
        self.pos = 0
        self.math = math

    def peek(self) -> str:
        pos = self.pos
        while pos < len(self.tokens) and self.tokens[pos].isspace():
            pos += 1
        return self.tokens[pos] if pos < len(self.tokens) else ""

    def take(self) -> str:
        while self.pos < len(self.tokens) and self.tokens[self.pos].isspace():
            self.pos += 1
        token = self.peek()
        if token:
            self.pos += 1
        return token

    def argument(self) -> tuple[str, str]:
        while self.pos < len(self.tokens) and self.tokens[self.pos].isspace():
            self.pos += 1
        token = self.peek()
        if token in ("{", "(", "["):
            end = {"{": "}", "(": ")", "[": "]"}[token]
            start = self.pos + 1
            depth = 1
            self.pos += 1
            while self.pos < len(self.tokens):
                current = self.tokens[self.pos]
                if current == token:
                    depth += 1
                elif current == end:
                    depth -= 1
                    if depth == 0:
                        break
                self.pos += 1
            raw = "".join(self.tokens[start:self.pos])
            if self.pos < len(self.tokens):
                self.pos += 1
            return _Reader(raw, True).read(), raw
        if not token:
            return "", ""
        name = token.lstrip("\\")
        if name in _FUNCTIONS or (token.startswith("\\") and name in {*_SYMBOLS, "frac", "dfrac", "tfrac", "sqrt"}):
            start = self.pos
            spoken = self.read(single=True)
            return spoken, "".join(self.tokens[start:self.pos])
        self.pos += 1
        if token in ("-", "−", "+"):
            spoken, raw = self.argument()
            return ("negative " if token != "+" else "positive ") + spoken, token + raw
        return _Reader(token, True).read(), token

    def power(self) -> str:
        spoken, raw = self.argument()
        if raw.strip() == "2":
            return "squared"
        if raw.strip() == "3":
            return "cubed"
        # Spoken boundaries retain the scope of compound and nested exponents.
        simple = bool(re.fullmatch(r"-?(?:\d+(?:\.\d+)?|[a-zA-Z])", raw.strip()))
        return f"to the power of {spoken}" + ("" if simple else " end exponent")

    def starts_operand(self) -> bool:
        pos = self.pos
        while pos < len(self.tokens) and (
            self.tokens[pos].isspace()
            or self.tokens[pos] in ("$", "$$", r"\(", r"\[", r"\)", r"\]")
        ):
            pos += 1
        token = self.tokens[pos] if pos < len(self.tokens) else ""
        name = token.lstrip("\\")
        return bool(
            token in ("{", "(", "[", "-", "−")
            or re.fullmatch(r"\d+(?:\.\d+)?|[a-zA-Z]", token)
            or (token.startswith("\\") and name in {*_FUNCTIONS, *_SYMBOLS, "frac", "dfrac", "tfrac", "sqrt"})
            or name in _FUNCTIONS
        )

    @staticmethod
    def scoped(spoken: str, raw: str) -> str:
        if re.search(
            r"[+=/*×÷]|(?<=[\w)}])\s*[-−]|\\(?:cdot|times|div)\b"
            r"|\d\s*[a-zA-Z\\(]|\b[a-zA-Z]\s+[a-zA-Z]\b", raw,
        ):
            return f"open parenthesis {spoken} close parenthesis"
        return spoken

    def read(self, single: bool = False) -> str:
        out: list[str] = []
        previous_math = False
        while self.pos < len(self.tokens):
            token = self.tokens[self.pos]
            self.pos += 1
            if token.isspace():
                out.append(" ")
                continue
            if token in ("$", "$$", r"\(", r"\[", r"\)", r"\]"):
                self.math = not self.math if token.startswith("$") else token in (r"\(", r"\[")
                out.append(" ")
                continue
            name = token.lstrip("\\")
            command = token.startswith("\\")
            if command and name in ("frac", "dfrac", "tfrac"):
                numerator, raw_num = self.argument()
                denominator, raw_den = self.argument()
                if raw_num.strip() == "d" and re.fullmatch(r"d\s*[a-zA-Z]", raw_den.strip()):
                    spoken = f"derivative with respect to {raw_den.strip()[-1]}"
                else:
                    spoken = f"start fraction {numerator} over {denominator} end fraction"
                out.append(f" {spoken} ")
                previous_math = True
            elif name in _FUNCTIONS and (command or self.peek() in ("(", "{", "^", "_") or self.starts_operand()):
                power = ""
                base = ""
                while self.peek() == "^" or (name == "log" and self.peek() == "_"):
                    if self.take() == "^":
                        power += " " + self.power()
                    else:
                        base_spoken, base_raw = self.argument()
                        base = " base " + self.scoped(base_spoken, base_raw)
                spoken = _FUNCTIONS[name] + power + base
                if self.starts_operand():
                    # TeX braces are invisible; only visible brackets power the function.
                    grouped = self.peek() in ("(", "[")
                    arg, raw = self.argument()
                    if self.peek() == "^":
                        self.take()
                        suffix = " " + self.power()
                        if grouped:
                            spoken = _FUNCTIONS[name] + power + suffix + base
                        else:
                            arg += suffix
                    spoken += " of " + self.scoped(arg, raw)
                out.append(f" {spoken} ")
                previous_math = True
            elif command and name == "sqrt":
                index = ""
                if self.peek() == "[":
                    index, _ = self.argument()
                arg, raw = self.argument()
                prefix = "square root" if not index else f"root of order {index}"
                out.append(f" {prefix} of {self.scoped(arg, raw)} end root ")
                previous_math = True
            elif command and name in ("text", "mathrm", "operatorname"):
                arg, _ = self.argument()
                out.append(f" {arg} ")
                previous_math = False
            elif command and name in _SYMBOLS:
                out.append(f" {_SYMBOLS[name]} ")
                previous_math = name in ("pi", "theta", "alpha", "beta", "gamma", "delta", "infty")
            elif token == "^":
                out.append(" " + self.power() + " ")
                previous_math = True
            elif token in ("-", "−"):
                # Preserve prose hyphens; a sign must precede a supported operand.
                if self.math or self.starts_operand():
                    out.append(" minus " if previous_math else " negative ")
                    previous_math = False
                else:
                    out.append(token)
                    previous_math = False
            elif token in _OPERATORS:
                out.append(f" {_OPERATORS[token]} ")
                previous_math = False
            elif token == "/" and (self.math or previous_math):
                out.append(" over ")
                previous_math = False
            elif token in ("{", "(", "["):
                self.pos -= 1
                arg, raw = self.argument()
                is_math = self.math or self.peek() == "^" or bool(re.search(r"[\\^=+*/]|\d|^[a-zA-Z]$", raw))
                if token == "{" or is_math:
                    out.append(f" open parenthesis {arg} close parenthesis ")
                else:
                    out.append(token + raw + {"(": ")", "[": "]"}[token])
                previous_math = is_math
            elif command and token in (r"\,", r"\;", r"\!", r"\ ", r"\\"):
                out.append(" ")
            else:
                # Unknown commands remain recognizable rather than silently disappearing.
                is_math = bool(re.fullmatch(r"\d+(?:\.\d+)?|[a-zA-Z]", token))
                if is_math and previous_math:
                    out.append(" ")
                out.append(token)
                previous_math = is_math
            if single:
                break
        return _clean("".join(out))


def to_spoken_text(text: str | None) -> str:
    """Normalize supported inline/display math and bare formulas for either avatar."""
    text = str(text or "")
    text = re.sub(r"\\(?:left|right)\b", "", text)
    text = re.sub(r"\\(?:begin|end)\{[^}]+\}", " ", text)
    return _Reader(text).read()
