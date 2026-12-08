"""Narrow, authenticated OpenAI-compatible gateway for Tavus Custom LLM."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse

from digital_professor.tavus_context import TavusContextError, verify_tavus_context


_log = logging.getLogger(__name__)
_MAX_REQUEST_BYTES = 256_000
_MAX_TRANSCRIPT_BYTES = 30_000
_CONTEXT_PATTERN = re.compile(
    r"DP_SESSION_CONTEXT_BEGIN\s+([A-Za-z0-9_-]+\.[a-f0-9]{64})\s+DP_SESSION_CONTEXT_END"
)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if not os.getenv("DIGITAL_PROFESSOR_SKIP_DOTENV"):
    load_dotenv(PROJECT_ROOT / ".env")


BackendTurn = Callable[[str, str, str, str, str], dict[str, Any]]


def create_gateway_app(*, backend_turn: BackendTurn | None = None) -> FastAPI:
    """Build an isolated app exposing only Tavus's authenticated completion route."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def report_failed_turn(request: Request, call_next):
        started = time.monotonic()
        response = await call_next(request)
        if request.url.path == "/chat/completions" and response.status_code >= 400:
            _log.warning("Tavus voice turn failed (HTTP %d, %.2fs). Check PAL credentials, session context and backend access.",
                         response.status_code, time.monotonic() - started)
        return response

    @app.post("/chat/completions")
    async def chat_completions(request: Request) -> StreamingResponse:
        expected_key = os.getenv("DP_TAVUS_LLM_API_KEY", "")
        if not expected_key:
            raise HTTPException(status_code=503, detail="Tavus gateway authentication is not configured.")
        authorization = request.headers.get("authorization", "")
        scheme, separator, supplied_key = authorization.partition(" ")
        if (
            scheme.lower() != "bearer"
            or not separator
            or not hmac.compare_digest(supplied_key, expected_key)
        ):
            raise HTTPException(status_code=401, detail="Unauthorized.")

        content_length = request.headers.get("content-length")
        if content_length:
            try:
                if int(content_length) > _MAX_REQUEST_BYTES:
                    raise HTTPException(status_code=413, detail="Tavus request is too large.")
            except ValueError as error:
                raise HTTPException(status_code=400, detail="Invalid Content-Length.") from error
        body = await request.body()
        if len(body) > _MAX_REQUEST_BYTES:
            raise HTTPException(status_code=413, detail="Tavus request is too large.")
        try:
            payload = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise HTTPException(status_code=400, detail="Invalid JSON request.") from error
        if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
            raise HTTPException(status_code=422, detail="A chat-completions messages array is required.")

        context_token = _context_token(payload["messages"])
        if context_token is None:
            raise HTTPException(status_code=401, detail="A signed Digital Professor session context is required.")
        context_secret = os.getenv("DP_TAVUS_CONTEXT_SECRET", "")
        if not context_secret:
            raise HTTPException(status_code=503, detail="Tavus session context validation is not configured.")
        try:
            verify_tavus_context(context_token, context_secret)
        except TavusContextError as error:
            raise HTTPException(status_code=401, detail="Invalid or expired session context.") from error

        student_text = _latest_user_text(payload["messages"])
        if not student_text or len(student_text.encode("utf-8")) > _MAX_TRANSCRIPT_BYTES:
            raise HTTPException(status_code=422, detail="A bounded student transcript is required.")

        backend_url = os.getenv("DP_TAVUS_BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")
        internal_key = os.getenv("DP_TAVUS_INTERNAL_API_KEY", "")
        if not internal_key:
            raise HTTPException(status_code=503, detail="Tavus backend authentication is not configured.")
        idempotency_key = hashlib.sha256(body).hexdigest()
        try:
            result = (
                backend_turn(
                    context_token,
                    student_text,
                    backend_url,
                    internal_key,
                    idempotency_key,
                )
                if backend_turn is not None
                else _call_digital_professor(
                    context_token,
                    student_text,
                    backend_url,
                    internal_key,
                    idempotency_key,
                )
            )
        except requests.RequestException as error:
            _log.warning("Tavus gateway could not reach the Digital Professor backend: %s", error)
            raise HTTPException(status_code=502, detail="Digital Professor is unavailable.") from error
        if not isinstance(result, dict) or not isinstance(result.get("text"), str) or not result["text"].strip():
            raise HTTPException(status_code=502, detail="Digital Professor returned no response.")

        return StreamingResponse(
            _completion_events(result["text"]),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app


def _call_digital_professor(
    context_token: str,
    student_text: str,
    backend_url: str,
    internal_key: str,
    idempotency_key: str,
) -> dict[str, Any]:
    response = requests.post(
        f"{backend_url}/api/tavus/internal-turn",
        json={
            "context_token": context_token,
            "text": student_text,
            "idempotency_key": idempotency_key,
        },
        headers={"X-DP-Internal-Key": internal_key},
        timeout=(3, 90),
    )
    if not response.ok:
        raise requests.HTTPError(
            f"Digital Professor returned HTTP {response.status_code}.",
            response=response,
        )
    result = response.json()
    if not isinstance(result, dict):
        raise requests.RequestException("Digital Professor returned an invalid response.")
    return result


def _context_token(messages: list[Any]) -> str | None:
    for message in messages:
        if not isinstance(message, dict):
            continue
        content = _message_text(message.get("content"))
        match = _CONTEXT_PATTERN.search(content)
        if match:
            return match.group(1)
    return None


def _latest_user_text(messages: list[Any]) -> str:
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") == "user":
            content = _message_text(message.get("content")).strip()
            if content:
                return content
            return ""
    return ""


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            item["text"]
            for item in content
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        ]
        return "\n".join(parts)
    return ""


def _completion_events(text: str) -> Iterator[str]:
    completion_id = f"chatcmpl-{secrets.token_urlsafe(12)}"
    created = int(time.time())
    yield _sse_chunk(
        completion_id,
        created,
        {"role": "assistant"},
        finish_reason=None,
    )
    for piece in _text_chunks(text):
        yield _sse_chunk(
            completion_id,
            created,
            {"content": piece},
            finish_reason=None,
        )
    yield _sse_chunk(completion_id, created, {}, finish_reason="stop")
    yield "data: [DONE]\n\n"


def _sse_chunk(
    completion_id: str,
    created: int,
    delta: dict[str, str],
    *,
    finish_reason: str | None,
) -> str:
    payload = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": "digital-professor",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _text_chunks(text: str, chunk_size: int = 96) -> Iterator[str]:
    position = 0
    while position < len(text):
        end = min(position + chunk_size, len(text))
        if end < len(text):
            boundary = text.rfind(" ", position, end)
            if boundary > position:
                end = boundary + 1
        yield text[position:end]
        position = end


app = create_gateway_app()
