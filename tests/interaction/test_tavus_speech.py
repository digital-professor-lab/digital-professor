"""Backend Tavus routes speak math without changing engine inputs or stored text."""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from digital_professor.runtime import DemoApplication
from digital_professor.speech import to_spoken_text
from digital_professor.tavus_context import issue_tavus_context
from digital_professor.webapp.app import _assessment_question_speech, create_app


CONTEXT_SECRET = "test-context-secret-that-is-long-enough"
INTERNAL_KEY = "test-internal-key-that-is-long-enough"
RATING_PROMPT = "How did this question feel? Say too easy, just right, or too hard."
RAW_INPUT = r"I used $-\cos^2(x)$ and $\ln(x)$."
QUESTION = {
    "prompt_latex": "Differentiate $x^2$.",
    "choices": [{"choice_id": "A", "content_latex": "$2x$"}],
}
QUESTION_SPEECH = "Next question: Differentiate x squared. A: 2 x"
COMPLETED_REPORT = {
    "assessment_complete": True,
    "course_progress": {"quiz_report": {"completed": True, "overall_score": 0.4616}},
}
COMPLETED_SPEECH = (
    "Quiz complete. Your overall score is 46.16 out of 100. "
    "Your strengths and areas to review are in your report."
)
INCOMPLETE_REPORT = {
    "assessment_complete": True,
    "course_progress": {
        "quiz_report": {"completed": False, "scored_question_count": 2, "question_limit": 5}
    },
}
INCOMPLETE_SPEECH = (
    "This session has ended with 2 of 5 questions scored. "
    "Your progress is saved, but there is no final quiz score yet."
)
MATH_CASES = [
    pytest.param("Differentiate $x^2$.", "Differentiate x squared.", id="square"),
    pytest.param("$2x$", "2 x", id="coefficient"),
    pytest.param(r"$-\cos^2(x)$", "negative cosine squared of x", id="negative-trig-power"),
    pytest.param(r"$-\cos(x^2)$", "negative cosine of x squared", id="negative-trig-argument"),
    pytest.param(r"$\ln(x)$", "natural log of x", id="natural-log"),
    pytest.param(
        r"Use $\frac{\sqrt{x^2 + 1}}{2x}$ and $\sin^2(x)$.",
        None,
        id="nested-math",
    ),
]


class AssessmentStub:
    def __init__(self) -> None:
        self.sessions = {"assessment-test": SimpleNamespace(status="active")}
        self.snapshot_result = {"status": "active", "question": deepcopy(QUESTION)}
        self.result = {}
        self.calls = []

    def snapshot(self, assessment_id: str) -> dict:
        self.calls.append(("snapshot", assessment_id))
        return self.snapshot_result

    def submit_response(self, assessment_id: str, response: str) -> dict:
        self.calls.append(("submit_response", assessment_id, response))
        return self.result

    def rate_and_continue(self, assessment_id: str, *, rating: str) -> dict:
        self.calls.append(("rate_and_continue", assessment_id, rating))
        return self.result


@pytest.fixture
def routes(monkeypatch, tmp_path):
    monkeypatch.setenv("DP_TAVUS_CONTEXT_SECRET", CONTEXT_SECRET)
    monkeypatch.setenv("DP_TAVUS_INTERNAL_API_KEY", INTERNAL_KEY)
    monkeypatch.setenv("DP_ASSESSMENT_DB", str(tmp_path / "assessment.sqlite3"))
    runtime = DemoApplication()
    monkeypatch.setattr(runtime, "restore_courses", lambda: None)
    runtime.sessions["session-test"] = SimpleNamespace(transcript=[])
    tutoring_calls = []
    tutoring_result = {}

    def run_turn(session_id: str, text: str) -> dict:
        tutoring_calls.append((session_id, text))
        return tutoring_result

    monkeypatch.setattr(runtime, "run_turn", run_turn)
    app = create_app(runtime=runtime)
    assessment = AssessmentStub()
    app.state.assessment = assessment
    with TestClient(app) as client:
        yield SimpleNamespace(
            app=app,
            client=client,
            runtime=runtime,
            assessment=assessment,
            tutoring_calls=tutoring_calls,
            tutoring_result=tutoring_result,
        )


def assert_speech(actual: str, expected: str) -> None:
    assert actual == expected
    assert all(marker not in actual for marker in ("$", "\\", "^"))
    assert "natural natural log" not in actual
    assert to_spoken_text(actual) == actual


@pytest.mark.parametrize("question_number", [1, 7, 20])
def test_assessment_question_speech_preserves_twenty_question_prefix(question_number):
    question = deepcopy(QUESTION)

    speech = _assessment_question_speech(
        question, question_number=question_number, question_limit=20
    )

    assert_speech(
        speech, f"Question {question_number} of 20: Differentiate x squared. A: 2 x"
    )
    assert question == QUESTION


def internal_turn_twice(routes, *, mode: str, text: str = RAW_INPUT) -> str:
    token, token_id, expires_at = issue_tavus_context(CONTEXT_SECRET)
    routes.app.state.tavus_contexts[token_id] = {
        "mode": mode,
        "target_id": "session-test" if mode == "tutoring" else "assessment-test",
        "expires_at": expires_at,
    }
    request = {"context_token": token, "text": text, "idempotency_key": "a" * 64}
    headers = {"X-DP-Internal-Key": INTERNAL_KEY}
    first = routes.client.post("/api/tavus/internal-turn", json=request, headers=headers)
    repeated = routes.client.post("/api/tavus/internal-turn", json=request, headers=headers)
    assert first.status_code == repeated.status_code == 200
    assert repeated.json() == first.json()
    assert routes.app.state.tavus_results[request["idempotency_key"]]["response"] == first.json()
    return first.json()["text"]


@pytest.mark.parametrize(("raw", "expected"), MATH_CASES)
def test_tutoring_greeting_speaks_latest_assistant_math_without_mutating_transcript(
    routes, raw, expected
) -> None:
    transcript = [
        {"role": "assistant", "content": "An older greeting."},
        {"role": "assistant", "content": raw},
        {"role": "user", "content": "Do not speak this user message."},
    ]
    routes.runtime.sessions["session-test"].transcript = deepcopy(transcript)

    response = routes.client.post(
        "/api/tavus/context", json={"mode": "tutoring", "session_id": "session-test"}
    )

    assert response.status_code == 200
    assert_speech(response.json()["custom_greeting"], expected or to_spoken_text(raw))
    assert routes.runtime.sessions["session-test"].transcript == transcript
    assert routes.tutoring_calls == routes.assessment.calls == []


@pytest.mark.parametrize(
    ("snapshot", "expected"),
    [
        pytest.param(
            {"status": "active", "question": QUESTION}, QUESTION_SPEECH, id="question"
        ),
        pytest.param(
            {
                "status": "active",
                "retry_required": True,
                "retry_prompt": r"Try $-\cos^2(x)$.",
                "question": QUESTION,
            },
            "Try negative cosine squared of x.",
            id="retry",
        ),
        pytest.param(
            {
                "status": "awaiting_rating",
                "evaluation": {"feedback_latex": r"Use $\ln(x)$."},
                "question": QUESTION,
            },
            f"Use natural log of x. {RATING_PROMPT}",
            id="awaiting-rating",
        ),
    ],
)
def test_assessment_greetings_speak_engine_snapshot_without_mutation(routes, snapshot, expected):
    routes.assessment.sessions["assessment-test"].status = snapshot["status"]
    routes.assessment.snapshot_result = deepcopy(snapshot)

    response = routes.client.post(
        "/api/tavus/context", json={"mode": "assessment", "assessment_id": "assessment-test"}
    )

    assert response.status_code == 200
    assert_speech(response.json()["custom_greeting"], expected)
    assert routes.assessment.snapshot_result == snapshot
    assert routes.assessment.calls == [("snapshot", "assessment-test")]
    assert routes.tutoring_calls == []


@pytest.mark.parametrize(("raw", "expected"), MATH_CASES)
@pytest.mark.parametrize("completed", [False, True], ids=["feedback", "handoff"])
def test_tutoring_turn_speaks_and_caches_math_but_passes_raw_input(routes, raw, expected, completed):
    result = {"message": raw, "tutoring_completed": completed}
    routes.tutoring_result.update(result)
    expected = expected or to_spoken_text(raw)
    if completed:
        expected += (
            " Learning is complete. We are now moving to the Assessment. "
            "Please answer the questions, choosing option A, B, C, or D when applicable."
        )

    speech = internal_turn_twice(routes, mode="tutoring")

    assert_speech(speech, expected)
    assert routes.tutoring_calls == [("session-test", RAW_INPUT)]
    assert routes.tutoring_result == result
    assert routes.assessment.calls == []


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        pytest.param(
            {"evaluation": {"feedback_latex": r"Use $-\cos(x^2)$."}},
            f"Use negative cosine of x squared. {RATING_PROMPT}",
            id="feedback",
        ),
        pytest.param(
            {
                "retry_required": True,
                "retry_prompt": r"Try $-\cos^2(x)$ and $\ln(x)$.",
                "evaluation": {"feedback_latex": "Do not speak this fallback."},
            },
            "Try negative cosine squared of x and natural log of x.",
            id="retry",
        ),
        pytest.param(
            {
                "retry_limit_reached": True,
                "final_feedback": r"The answer is $\ln(x)$.",
                "question": {
                    "prompt_latex": r"Compare $\ln(x)$ with $x^2$.",
                    "choices": [{"choice_id": "A", "content_latex": r"$\ln(x)$"}],
                },
            },
            (
                "The answer is natural log of x. "
                "Next question: Compare natural log of x with x squared. A: natural log of x"
            ),
            id="raw-feedback-with-nested-normalized-question",
        ),
        pytest.param(
            {
                "retry_limit_reached": True,
                "final_feedback": r"Use $\ln(x)$.",
                "question": {
                    "prompt_latex": "Differentiate natural log of x.",
                    "choices": [{"choice_id": "A", "content_latex": "natural log of x"}],
                },
            },
            (
                "Use natural log of x. "
                "Next question: Differentiate natural log of x. A: natural log of x"
            ),
            id="raw-feedback-with-already-spoken-question",
        ),
        pytest.param(
            {
                **COMPLETED_REPORT,
                "final_feedback": r"The answer is $\ln(x)$, not $-\cos^2(x)$.",
            },
            f"The answer is natural log of x, not negative cosine squared of x. {COMPLETED_SPEECH}",
            id="final-feedback-and-quiz-conclusion",
        ),
        pytest.param(COMPLETED_REPORT, COMPLETED_SPEECH, id="quiz-conclusion"),
        pytest.param(INCOMPLETE_REPORT, INCOMPLETE_SPEECH, id="saved-progress"),
    ],
)
def test_assessment_turn_speaks_and_caches_engine_result_but_passes_raw_input(
    routes, result, expected
) -> None:
    routes.assessment.result = deepcopy(result)

    speech = internal_turn_twice(routes, mode="assessment")

    assert_speech(speech, expected)
    assert routes.assessment.calls == [("submit_response", "assessment-test", RAW_INPUT)]
    assert routes.assessment.result == result
    assert routes.tutoring_calls == []


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        pytest.param({"question": QUESTION}, QUESTION_SPEECH, id="next-question"),
        pytest.param(
            {
                "question": {
                    "prompt_latex": "Differentiate natural log of x.",
                    "choices": [{"choice_id": "A", "content_latex": r"$\ln(x)$"}],
                }
            },
            "Next question: Differentiate natural log of x. A: natural log of x",
            id="already-spoken-prompt-with-raw-choice",
        ),
        pytest.param(COMPLETED_REPORT, COMPLETED_SPEECH, id="quiz-conclusion"),
        pytest.param(INCOMPLETE_REPORT, INCOMPLETE_SPEECH, id="saved-progress"),
    ],
)
def test_assessment_rating_speaks_and_caches_engine_selected_result(routes, result, expected):
    routes.assessment.sessions["assessment-test"].status = "awaiting_rating"
    routes.assessment.result = deepcopy(result)

    speech = internal_turn_twice(routes, mode="assessment", text="I think it was too hard.")

    assert_speech(speech, expected)
    assert routes.assessment.calls == [("rate_and_continue", "assessment-test", "too_hard")]
    assert routes.assessment.result == result
    assert routes.tutoring_calls == []
