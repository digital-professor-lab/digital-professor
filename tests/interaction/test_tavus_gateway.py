"""The public Tavus gateway exposes one authenticated route and delegates to DP."""

from __future__ import annotations

from fastapi.testclient import TestClient

from digital_professor.tavus_context import issue_tavus_context
from digital_professor.webapp.tavus_gateway import create_gateway_app


LLM_API_KEY = "test-tavus-llm-key"
CONTEXT_SECRET = "test-context-secret-that-is-long-enough"
INTERNAL_KEY = "test-internal-key-that-is-long-enough"


def _environment(monkeypatch) -> None:
    monkeypatch.setenv("DP_TAVUS_LLM_API_KEY", LLM_API_KEY)
    monkeypatch.setenv("DP_TAVUS_CONTEXT_SECRET", CONTEXT_SECRET)
    monkeypatch.setenv("DP_TAVUS_INTERNAL_API_KEY", INTERNAL_KEY)
    monkeypatch.setenv("DP_TAVUS_BACKEND_URL", "http://127.0.0.1:8000")


def test_tavus_gateway_authenticates_and_streams_existing_backend_response(monkeypatch) -> None:
    _environment(monkeypatch)
    token, _, _ = issue_tavus_context(CONTEXT_SECRET)
    calls: list[tuple[str, str, str, str, str]] = []

    def backend_turn(
        context_token: str,
        student_text: str,
        backend_url: str,
        internal_key: str,
        idempotency_key: str,
    ) -> dict[str, str]:
        calls.append((context_token, student_text, backend_url, internal_key, idempotency_key))
        return {"text": "Identify the outer function first."}

    client = TestClient(create_gateway_app(backend_turn=backend_turn))
    payload = {
        "model": "digital-professor",
        "stream": True,
        "messages": [
            {
                "role": "system",
                "content": f"DP_SESSION_CONTEXT_BEGIN {token} DP_SESSION_CONTEXT_END",
            },
            {"role": "user", "content": "I am stuck on the chain rule."},
        ],
    }

    response = client.post(
        "/chat/completions",
        headers={"Authorization": f"Bearer {LLM_API_KEY}"},
        json=payload,
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "Identify the outer function first." in response.text
    assert "data: [DONE]" in response.text
    assert token not in response.text
    assert len(calls) == 1
    assert calls[0][1:4] == (
        "I am stuck on the chain rule.",
        "http://127.0.0.1:8000",
        INTERNAL_KEY,
    )
    assert len(calls[0][4]) == 64


def test_tavus_gateway_rejects_bad_auth_and_unsigned_context(monkeypatch) -> None:
    _environment(monkeypatch)
    calls: list[str] = []

    def backend_turn(*args) -> dict[str, str]:
        calls.append("called")
        return {"text": "Should not run."}

    client = TestClient(create_gateway_app(backend_turn=backend_turn))
    payload = {
        "messages": [
            {"role": "system", "content": "DP_SESSION_CONTEXT_BEGIN invalid DP_SESSION_CONTEXT_END"},
            {"role": "user", "content": "Hello."},
        ]
    }

    unauthorized = client.post("/chat/completions", json=payload)
    invalid_context = client.post(
        "/chat/completions",
        headers={"Authorization": f"Bearer {LLM_API_KEY}"},
        json=payload,
    )

    assert unauthorized.status_code == 401
    assert invalid_context.status_code == 401
    assert calls == []


def test_tavus_gateway_does_not_expose_the_main_backend() -> None:
    client = TestClient(create_gateway_app(backend_turn=lambda *args: {"text": "unused"}))

    assert client.get("/api/status").status_code == 404
    assert client.get("/docs").status_code == 404
    assert client.get("/").status_code == 404
