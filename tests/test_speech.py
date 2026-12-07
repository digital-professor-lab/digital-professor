"""Offline speech contract shared by Python and the browser's pure converter."""

from __future__ import annotations

import ctypes
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from digital_professor.speech import to_spoken_text


CASES = [
    (None, ""),
    ("", ""),
    ("Say too easy, just right, or too hard.", "Say too easy, just right, or too hard."),
    ("A well-supported answer (too-easy).", "A well-supported answer (too-easy)."),
    ("Use the natural log of x.", "Use the natural log of x."),
    ("Keep a log of your work.", "Keep a log of your work."),
    (r"$-\cos^2(x)$", "negative cosine squared of x"),
    (r"$-\cos^{2}(x)$", "negative cosine squared of x"),
    (r"$−\cos^{2}\left(x\right)$", "negative cosine squared of x"),
    ("-cos^2(x)", "negative cosine squared of x"),
    (r"\(-\cos^2 x\)", "negative cosine squared of x"),
    (r"$-\cos(x^2)$", "negative cosine of x squared"),
    (r"$-\cos(x)^2$", "negative cosine squared of x"),
    (r"$-\cos{x}^2$", "negative cosine of x squared"),
    (r"$\ln{e}^x$", "natural log of e to the power of x"),
    (r"$\ln(e)^x$", "natural log to the power of x of e"),
    (r"$\cos x^2$", "cosine of x squared"),
    (r"$\sin^3(x)+\tan^2(x)$", "sine cubed of x plus tangent squared of x"),
    (r"$\cos(x+1)$", "cosine of open parenthesis x plus 1 close parenthesis"),
    (r"$\cos^2(x)\cdot x$", "cosine squared of x times x"),
    (r"$\cos^2(x\cdot x)$", "cosine squared of open parenthesis x times x close parenthesis"),
    (r"$\cos(2x)$", "cosine of open parenthesis 2 x close parenthesis"),
    (r"$\cos(xy)$", "cosine of xy"),
    (r"$\sin\log_2(x)$", "sine of open parenthesis log base 2 of x close parenthesis"),
    (r"$x-2x$", "x minus 2 x"),
    ("$x$-2", "x minus 2"),
    ("$x$ - $y$", "x minus y"),
    (r"\(x\)-\[y\]", "x minus y"),
    (r"$x=-2$", "x equals negative 2"),
    (r"$x-(-2)$", "x minus open parenthesis negative 2 close parenthesis"),
    (r"$-\frac{1}{x}$", "negative start fraction 1 over x end fraction"),
    (r"$\frac{-1}{x}$", "start fraction negative 1 over x end fraction"),
    (
        r"$\frac{-\cos^2(x)}{1+x^2}$",
        "start fraction negative cosine squared of x over 1 plus x squared end fraction",
    ),
    (
        r"$\frac{1}{\frac{x}{y}}$",
        "start fraction 1 over start fraction x over y end fraction end fraction",
    ),
    (
        r"$\frac{\frac{x+1}{x-1}}{y}$",
        "start fraction start fraction x plus 1 over x minus 1 end fraction over y end fraction",
    ),
    (r"$\tfrac{1}{2}+\dfrac{3}{4}$", "start fraction 1 over 2 end fraction plus start fraction 3 over 4 end fraction"),
    (r"$1/x$", "1 over x"),
    (
        r"Differentiate $\dfrac{d}{dx}\sin(x^2)$.",
        "Differentiate derivative with respect to x sine of x squared.",
    ),
    (r"\[\frac{d}{dt}t^3\]", "derivative with respect to t t cubed"),
    (r"$\ln(x)$", "natural log of x"),
    (r"$\ln x$", "natural log of x"),
    (r"$\log(x)$", "log of x"),
    (r"$\log_{10}(x)$", "log base 10 of x"),
    (r"$\log_2^3(x)$", "log cubed base 2 of x"),
    (r"$\log^3_2(x)$", "log cubed base 2 of x"),
    (r"$\log_2(x)^3$", "log cubed base 2 of x"),
    (r"$\log_{2^3}(x)$", "log base 2 cubed of x"),
    (r"$x^2+x^3+x^{10}$", "x squared plus x cubed plus x to the power of 10"),
    (r"$x^{-2}$", "x to the power of negative 2"),
    (r"$x^{n+1}$", "x to the power of n plus 1 end exponent"),
    (r"$e^{2x}$", "e to the power of 2 x end exponent"),
    (r"$e^{-x^2}$", "e to the power of negative x squared end exponent"),
    (r"$(x+1)^2$", "open parenthesis x plus 1 close parenthesis squared"),
    (r"$$2x\cdot\cos(x^2)$$", "2 x times cosine of x squared"),
    (r"$\sqrt{x^2+1}$", "square root of open parenthesis x squared plus 1 close parenthesis end root"),
    (r"$\sqrt[3]{x}$", "root of order 3 of x end root"),
    (r"$\frac{\sqrt{x}}{x^2}$", "start fraction square root of x end root over x squared end fraction"),
    (r"Use $\ln(x)$, then $-\cos^2(x)$.", "Use natural log of x, then negative cosine squared of x."),
    (r"$\theta\leq\pi$", "theta less than or equal to pi"),
    (r"$2\times x\neq 0$", "2 times x not equal to 0"),
    (r"$\arcsin(x)$", "arc sine of x"),
    (r"$\arccos(x)$", "arc cosine of x"),
    (r"$\arctan(x)$", "arc tangent of x"),
    (r"$\gamma-\delta$", "gamma minus delta"),
    (r"$\delta-\gamma$", "delta minus gamma"),
    (r"$\gamma\mp\delta$", "gamma minus or plus delta"),
    (r"$\arcsin(\gamma)+\arccos(\delta)\mp\arctan(x)$", "arc sine of gamma plus arc cosine of delta minus or plus arc tangent of x"),
    (r"$\unsupported{x}$", r"\unsupported open parenthesis x close parenthesis"),
]


@pytest.mark.parametrize(("raw", "expected"), CASES)
def test_supported_math_speech_is_correct_and_idempotent(raw, expected):
    assert to_spoken_text(raw) == expected
    assert to_spoken_text(expected) == expected


def _javascript_result(script: str) -> list:
    node = shutil.which("node")
    if node:
        result = subprocess.run(
            [node, "-e", f"process.stdout.write({script});"],
            capture_output=True, text=True, check=True, timeout=20,
        )
        return json.loads(result.stdout)
    if sys.platform != "darwin":
        pytest.skip("Speech parity requires Node or the system JavaScriptCore runtime.")

    # The system runtime evaluates only the pure converter: no browser or network.
    js = ctypes.CDLL("/System/Library/Frameworks/JavaScriptCore.framework/JavaScriptCore")
    pointer = ctypes.c_void_p
    js.JSGlobalContextCreate.argtypes = [pointer]
    js.JSGlobalContextCreate.restype = pointer
    js.JSStringCreateWithUTF8CString.argtypes = [ctypes.c_char_p]
    js.JSStringCreateWithUTF8CString.restype = pointer
    js.JSEvaluateScript.argtypes = [pointer, pointer, pointer, pointer, ctypes.c_int, ctypes.POINTER(pointer)]
    js.JSEvaluateScript.restype = pointer
    js.JSValueToStringCopy.argtypes = [pointer, pointer, ctypes.POINTER(pointer)]
    js.JSValueToStringCopy.restype = pointer
    js.JSStringGetMaximumUTF8CStringSize.argtypes = [pointer]
    js.JSStringGetMaximumUTF8CStringSize.restype = ctypes.c_size_t
    js.JSStringGetUTF8CString.argtypes = [pointer, pointer, ctypes.c_size_t]
    js.JSStringGetUTF8CString.restype = ctypes.c_size_t
    js.JSStringRelease.argtypes = [pointer]
    js.JSGlobalContextRelease.argtypes = [pointer]
    context = js.JSGlobalContextCreate(None)
    source = js.JSStringCreateWithUTF8CString(script.encode())
    rendered = None
    try:
        exception = pointer()
        value = js.JSEvaluateScript(context, source, None, None, 1, ctypes.byref(exception))
        rendered = js.JSValueToStringCopy(context, exception.value or value, None)
        size = js.JSStringGetMaximumUTF8CStringSize(rendered)
        buffer = ctypes.create_string_buffer(size)
        js.JSStringGetUTF8CString(rendered, buffer, size)
        result = buffer.value.decode()
        assert not exception.value, result
        return json.loads(result)
    finally:
        if rendered:
            js.JSStringRelease(rendered)
        js.JSStringRelease(source)
        js.JSGlobalContextRelease(context)


def test_browser_and_backend_share_speech_contract_without_double_conversion():
    page = (Path(__file__).resolve().parents[1] / "src/digital_professor/webapp/static/index.html").read_text()
    converter = page.split("function toTavusSpeech(text){", 1)[1].split("function speakForTavus", 1)[0]
    converter = "function toTavusSpeech(text){" + converter
    values = [raw for raw, _ in CASES] + [expected for _, expected in CASES]
    script = (
        "(()=>{" + converter + f"\nconst values={json.dumps(values)};"
        "return JSON.stringify(values.map(value=>{"
        "const spoken=toTavusSpeech(value); return [spoken,toTavusSpeech(spoken)];}));})()"
    )
    results = _javascript_result(script)
    assert results == [[to_spoken_text(value)] * 2 for value in values]
