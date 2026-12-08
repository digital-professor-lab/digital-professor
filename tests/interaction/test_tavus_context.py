"""Signed Tavus context and backend dispatch stay bound to existing DP sessions."""

from __future__ import annotations

from types import SimpleNamespace

from fastapi.testclient import TestClient

from digital_professor.runtime import DemoApplication
from digital_professor.tavus_context import (
    TavusContextError,
    issue_tavus_context,
    verify_tavus_context,
)
from digital_professor.webapp.app import create_app


CONTEXT_SECRET = "test-context-secret-that-is-long-enough"
INTERNAL_KEY = "test-internal-key-that-is-long-enough"


def test_tavus_context_token_is_opaque_signed_and_expires() -> None:
    token, token_id, expires_at = issue_tavus_context(
        CONTEXT_SECRET,
        ttl_seconds=60,
        now=1_000,
    )

    claims = verify_tavus_context(token, CONTEXT_SECRET, now=1_010)

    assert claims == {
        "version": 1,
        "token_id": token_id,
        "expires_at": expires_at,
    }
    assert "session-id" not in token

    try:
        verify_tavus_context(token, CONTEXT_SECRET, now=1_061)
    except TavusContextError:
        pass
    else:
        raise AssertionError("Expired Tavus context tokens must be rejected.")


def test_tavus_context_endpoint_binds_an_existing_tutoring_session(monkeypatch) -> None:
    monkeypatch.setenv("DP_TAVUS_CONTEXT_SECRET", CONTEXT_SECRET)
    runtime = DemoApplication()
    runtime.sessions["session-test"] = SimpleNamespace(
        transcript=[{"role": "assistant", "content": "Start by identifying the outer function."}]
    )
    app = create_app(runtime=runtime)

    response = TestClient(app).post(
        "/api/tavus/context",
        json={"mode": "tutoring", "session_id": "session-test"},
    )

    assert response.status_code == 200
    body = response.json()
    token = body["context"].split()[1]
    claims = verify_tavus_context(token, CONTEXT_SECRET)
    assert body["custom_greeting"] == "Start by identifying the outer function."
    assert "session-test" not in token
    assert app.state.tavus_contexts[claims["token_id"]]["target_id"] == "session-test"
    report = {"context_token": body["diagnostic_token"], "deployment_id": "05726aba-df97-4fe4-96eb-bbf14a534c76"}
    assert TestClient(app).post("/api/tavus/playback-timeout", json=report).status_code == 204
    assert any(row["event"] == "avatar_reply_timeout" for row in runtime.trace_store.read_session("session-test"))
    assert TestClient(app).post("/api/tavus/playback-timeout", json={**report, "context_token":"invalid"}).status_code == 401


def test_internal_tavus_turn_requires_auth_and_reuses_tutoring_runtime(monkeypatch) -> None:
    monkeypatch.setenv("DP_TAVUS_CONTEXT_SECRET", CONTEXT_SECRET)
    monkeypatch.setenv("DP_TAVUS_INTERNAL_API_KEY", INTERNAL_KEY)
    runtime = DemoApplication()
    runtime.sessions["session-test"] = SimpleNamespace(transcript=[])
    calls: list[tuple[str, str]] = []

    def run_turn(session_id: str, text: str) -> dict[str, str]:
        calls.append((session_id, text))
        return {"message": "Use the chain rule."}

    runtime.run_turn = run_turn
    app = create_app(runtime=runtime)
    token, token_id, expires_at = issue_tavus_context(CONTEXT_SECRET)
    app.state.tavus_contexts[token_id] = {
        "mode": "tutoring",
        "target_id": "session-test",
        "expires_at": expires_at,
    }
    client = TestClient(app)
    request = {
        "context_token": token,
        "text": "I am stuck.",
        "idempotency_key": "a" * 64,
    }

    assert client.post("/api/tavus/internal-turn", json=request).status_code == 401
    headers = {"X-DP-Internal-Key": INTERNAL_KEY}
    first = client.post("/api/tavus/internal-turn", json=request, headers=headers)
    repeated = client.post("/api/tavus/internal-turn", json=request, headers=headers)

    assert first.status_code == 200
    assert first.json() == {"text": "Use the chain rule."}
    assert repeated.json() == first.json()
    assert calls == [("session-test", "I am stuck.")]


def test_tavus_math_speech_handles_negative_powers_and_subtraction() -> None:
    from digital_professor.webapp.app import _tavus_speech_text

    assert _tavus_speech_text(r"$-\cos^2(x)$") == "negative cosine squared of x"
    assert _tavus_speech_text(r"$-\cos^2 x$") == "negative cosine squared of x"
    assert _tavus_speech_text(r"$\dfrac{1-\ln x}{x^2}$") == "start fraction 1 minus natural log of x over x squared end fraction"
    assert _tavus_speech_text(r"$\exp((\ln x)^3)$") == "exponential of open parenthesis natural log of x close parenthesis cubed"
    assert _tavus_speech_text(r"Use $\theta^2$ and $\pi$.") == "Use theta squared and pi."


def test_internal_tavus_assessment_turn_uses_existing_assessment_service(monkeypatch) -> None:
    monkeypatch.setenv("DP_TAVUS_CONTEXT_SECRET", CONTEXT_SECRET)
    monkeypatch.setenv("DP_TAVUS_INTERNAL_API_KEY", INTERNAL_KEY)
    runtime = DemoApplication()
    app = create_app(runtime=runtime)
    calls: list[tuple[str, str]] = []

    class AssessmentStub:
        sessions = {"assessment-test": SimpleNamespace(status="active")}

        def submit_response(self, assessment_id: str, response: str) -> dict:
            calls.append((assessment_id, response))
            return {"evaluation": {"feedback_latex": "Your method is well supported."}}

    app.state.assessment = AssessmentStub()
    token, token_id, expires_at = issue_tavus_context(CONTEXT_SECRET)
    app.state.tavus_contexts[token_id] = {
        "mode": "assessment",
        "target_id": "assessment-test",
        "expires_at": expires_at,
    }

    response = TestClient(app).post(
        "/api/tavus/internal-turn",
        headers={"X-DP-Internal-Key": INTERNAL_KEY},
        json={
            "context_token": token,
            "text": "I applied the product rule.",
            "idempotency_key": "b" * 64,
        },
    )

    assert response.status_code == 200
    assert response.json()["text"].startswith("Your method is well supported.")
    assert calls == [("assessment-test", "I applied the product rule.")]


def test_internal_tavus_retry_speaks_guidance_then_next_question_without_rating(
    monkeypatch,
) -> None:
    monkeypatch.setenv("DP_TAVUS_CONTEXT_SECRET", CONTEXT_SECRET)
    monkeypatch.setenv("DP_TAVUS_INTERNAL_API_KEY", INTERNAL_KEY)
    app = create_app(runtime=DemoApplication())
    calls: list[tuple[str, str]] = []

    class AssessmentStub:
        sessions = {"assessment-test": SimpleNamespace(status="active")}

        def submit_response(self, assessment_id: str, response: str) -> dict:
            calls.append((assessment_id, response))
            if len(calls) == 1:
                return {
                    "retry_required": True,
                    "retry_prompt": "Compare your choice with the cited passage.",
                    "attempt_number": 1,
                    "max_attempts": 3,
                    "evaluation": {"feedback_latex": "Not yet."},
                }
            if len(calls) == 3:
                return {
                    "assessment_complete": True,
                    "course_progress": {"quiz_report": {"completed": True, "overall_score": 0.4616}},
                }
            return {
                "retry_limit_reached": True,
                "assessment_complete": False,
                "final_feedback": "The supported answer is A.",
                "question": {
                    "prompt_latex": "Differentiate $x^2$.",
                    "choices": [{"choice_id": "A", "content_latex": "$2x$"}],
                },
            }

    app.state.assessment = AssessmentStub()
    token, token_id, expires_at = issue_tavus_context(CONTEXT_SECRET)
    app.state.tavus_contexts[token_id] = {
        "mode": "assessment",
        "target_id": "assessment-test",
        "expires_at": expires_at,
    }

    with TestClient(app) as client:
        retry = client.post(
            "/api/tavus/internal-turn",
            headers={"X-DP-Internal-Key": INTERNAL_KEY},
            json={
                "context_token": token,
                "text": "B",
                "idempotency_key": "d" * 64,
            },
        )
        advanced = client.post(
            "/api/tavus/internal-turn",
            headers={"X-DP-Internal-Key": INTERNAL_KEY},
            json={
                "context_token": token,
                "text": "C",
                "idempotency_key": "e" * 64,
            },
        )
        finished = client.post(
            "/api/tavus/internal-turn",
            headers={"X-DP-Internal-Key": INTERNAL_KEY},
            json={"context_token": token, "text": "A", "idempotency_key": "f" * 64},
        )

    assert retry.status_code == 200
    assert retry.json()["text"] == "Compare your choice with the cited passage."
    assert "question feel" not in retry.json()["text"]
    assert advanced.status_code == 200
    assert advanced.json()["text"] == (
        "The supported answer is A. Next question: Differentiate x squared. A: 2 x"
    )
    assert "question feel" not in advanced.json()["text"]
    assert finished.status_code == 200
    assert "46.16 out of 100" in finished.json()["text"] and "question feel" not in finished.json()["text"]
    assert calls == [("assessment-test", "B"), ("assessment-test", "C"), ("assessment-test", "A")]


def test_internal_tavus_assessment_rating_uses_engine_selected_next_question(monkeypatch) -> None:
    monkeypatch.setenv("DP_TAVUS_CONTEXT_SECRET", CONTEXT_SECRET)
    monkeypatch.setenv("DP_TAVUS_INTERNAL_API_KEY", INTERNAL_KEY)
    app = create_app(runtime=DemoApplication())
    ratings: list[tuple[str, str]] = []

    class AssessmentStub:
        sessions = {"assessment-test": SimpleNamespace(status="awaiting_rating")}

        def rate_and_continue(self, assessment_id: str, *, rating: str) -> dict:
            ratings.append((assessment_id, rating))
            return {
                "question": {
                    "prompt_latex": "Differentiate $x^2$.",
                    "choices": [{"choice_id": "A", "content_latex": "$2x$"}],
                }
            }

    app.state.assessment = AssessmentStub()
    token, token_id, expires_at = issue_tavus_context(CONTEXT_SECRET)
    app.state.tavus_contexts[token_id] = {
        "mode": "assessment",
        "target_id": "assessment-test",
        "expires_at": expires_at,
    }

    response = TestClient(app).post(
        "/api/tavus/internal-turn",
        headers={"X-DP-Internal-Key": INTERNAL_KEY},
        json={
            "context_token": token,
            "text": "I think it was too hard.",
            "idempotency_key": "c" * 64,
        },
    )

    assert response.status_code == 200
    assert response.json()["text"] == "Next question: Differentiate x squared. A: 2 x"
    assert ratings == [("assessment-test", "too_hard")]
