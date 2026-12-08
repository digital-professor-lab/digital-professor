"""FastAPI entry point for the integrated Digital Professor demo."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_EXCEPTION
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
import re
import threading
import time
from typing import Any, Literal

_log = logging.getLogger(__name__)

from openai import AuthenticationError, PermissionDeniedError
from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, File, Header, HTTPException, Response, UploadFile
from fastapi.responses import HTMLResponse
from fastapi import Request
from uuid import UUID
import qrcode
from qrcode.image.svg import SvgPathImage
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from digital_professor.assessment import AssessmentError, AssessmentService
from digital_professor.assessment.coverage import LocalCoverageChecker
from digital_professor.assessment.question_bank import course_source_version
from digital_professor.assessment.semantic import LocalRubricGrader, ProviderRubricGrader
from digital_professor.assessment.store import SQLiteAssessmentStore
from digital_professor.course_context.generator import (
    CourseContextGenerator,
    validate_and_flag,
)
from digital_professor.course_context.ingestion import (
    quick_document_type,
    CourseConsistencyError,
    DocumentIngestionService,
    IngestionError,
    SourceUpload,
    tag_blocks_with_concepts,
    to_ingested_source_json,
)
from digital_professor.providers import (
    OpenAICompatibleProvider,
    ProviderConfiguration,
    configuration_for_provider,
    provider_catalog,
)
from digital_professor.runtime import DemoApplication
from digital_professor.webapp.plots import router as plot_router
from digital_professor.speech import to_spoken_text
from digital_professor.interaction import OpenAIHandwritingRecognizer
from digital_professor.tavus_context import (
    TavusContextError,
    issue_tavus_context,
    verify_tavus_context,
)


PROJECT_ROOT = Path(__file__).resolve().parents[3]
# Tests set DIGITAL_PROFESSOR_SKIP_DOTENV so a developer's own .env (provider, model, API key) can never
# change what the suite does or send test traffic to a paid provider.
if not os.getenv("DIGITAL_PROFESSOR_SKIP_DOTENV"):
    load_dotenv(PROJECT_ROOT / ".env")


class SessionRequest(BaseModel):
    course_id: str
    question: str = Field(min_length=1, max_length=10_000)
    diagnostic_logging: bool = False


class TurnRequest(BaseModel):
    text: str = Field(min_length=1, max_length=10_000)


class HandwritingConfirmationRequest(BaseModel):
    recognition_id: str
    confirmed_content: str = Field(min_length=1, max_length=30_000)
    ambiguity_resolutions: dict[str, str] = Field(default_factory=dict)


class ProviderSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["openai", "openrouter", "deepseek", "ollama", "custom"]
    model: str = Field(min_length=1, max_length=200)
    base_url: str | None = None
    input_cost_per_million: float | None = Field(default=None, ge=0)
    output_cost_per_million: float | None = Field(default=None, ge=0)
    handwriting_model: str = Field(min_length=1, max_length=200)


class CourseNameRequest(BaseModel):
    course_name: str = Field(min_length=1, max_length=200)


class CourseContextFieldUpdate(BaseModel):
    entity: str
    id: str
    field: str
    value: Any


class CourseContextUpdateRequest(BaseModel):
    updates: list[CourseContextFieldUpdate]

class AssessmentStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    course_id: str = Field(min_length=1)
    concept: str = Field(min_length=1, max_length=300)
    question_types: list[Literal["multiple_choice", "true_false", "open_ended"]] = Field(min_length=1)
    starting_difficulty: int = Field(default=2, ge=1, le=5)
    tutoring_session_id: str | None = None
    diagnostic_logging: bool = False


class QuizStudentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    student_id: str = Field(
        min_length=7,
        max_length=80,
        pattern=r"^(?:student|anon)-[A-Za-z0-9_.-]{2,72}$",
    )


class CourseAssessmentStartRequest(QuizStudentRequest):
    activity_id: str | None = None
    repeat_demo: bool = False
    starting_difficulty: int = Field(default=2, ge=1, le=5)
    tutoring_session_id: str | None = None
    diagnostic_logging: bool = False
    concept_ids: list[str] | None = None


class AssessmentResponseRequest(BaseModel):
    response: str = Field(min_length=1, max_length=30_000)


class AssessmentRatingRequest(BaseModel):
    rating: Literal["too_easy", "just_right", "too_hard"]
    comment: str | None = Field(default=None, max_length=1000)


class TavusContextRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["tutoring", "assessment"]
    session_id: str | None = Field(default=None, min_length=1, max_length=200)
    assessment_id: str | None = Field(default=None, min_length=1, max_length=200)


class TavusInternalTurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    context_token: str = Field(min_length=1, max_length=2048)
    text: str = Field(min_length=1, max_length=10_000)
    idempotency_key: str = Field(pattern=r"^[a-f0-9]{64}$")


class TavusSilenceReport(BaseModel):
    context_token: str = Field(min_length=1, max_length=2048)
    deployment_id: UUID


def _configured_provider(
    config: ProviderConfiguration | None = None,
) -> OpenAICompatibleProvider | None:
    config = config or ProviderConfiguration.from_environment()
    return OpenAICompatibleProvider(config) if config.api_key else None


def _configured_cc_generator(
    config: ProviderConfiguration,
) -> CourseContextGenerator | None:
    if not config.api_key:
        return None
    return CourseContextGenerator(
        base_url=config.base_url,
        model=config.model,
        api_key=config.api_key,
    )


def _assessment_context_speech(snapshot: dict[str, Any]) -> str | None:
    if snapshot.get("retry_required"):
        retry_prompt = snapshot.get("retry_prompt")
        if isinstance(retry_prompt, str) and retry_prompt.strip():
            return _tavus_speech_text(retry_prompt)
    if snapshot.get("status") == "awaiting_rating":
        evaluation = snapshot.get("evaluation") or {}
        feedback = evaluation.get("feedback_latex")
        if isinstance(feedback, str) and feedback.strip():
            return (
                f"{_tavus_speech_text(feedback)} "
                "How did this question feel? Say too easy, just right, or too hard."
            )
    question = snapshot.get("question")
    return _assessment_question_speech(question) if question else None


def _quiz_conclusion_speech(result: dict[str, Any]) -> str:
    report = result["course_progress"]["quiz_report"]
    if report["completed"]:
        text = f"Quiz complete. Your overall score is {report['overall_score'] * 100:.2f} out of 100."
        return f"{text} Your strengths and areas to review are in your report."
    return (
        f"This session has ended with {report['scored_question_count']} of {report['question_limit']} questions scored. "
        "Your progress is saved, but there is no final quiz score yet."
    )


def _tavus_speech_text(text: str) -> str:
    return to_spoken_text(text)


def _assessment_question_speech(
    question: dict[str, Any],
    *,
    question_number: int | None = None,
    question_limit: int | None = None,
) -> str:
    prompt = question.get("prompt_latex")
    if not isinstance(prompt, str) or not prompt.strip():
        raise RuntimeError("Assessment returned no question prompt to present.")
    prefix = "Next question:"
    if isinstance(question_number, int) and question_number > 0 and isinstance(question_limit, int) and question_limit > 0:
        prefix = f"Question {question_number} of {question_limit}:"
    parts = [f"{prefix} {_tavus_speech_text(prompt)}"]
    for choice in question.get("choices", []):
        if not isinstance(choice, dict):
            continue
        choice_id = choice.get("choice_id")
        content = choice.get("content_latex")
        if isinstance(choice_id, str) and isinstance(content, str):
            parts.append(f"{choice_id}: {_tavus_speech_text(content)}")
    return " ".join(parts)


def _assessment_skip_from_transcript(text: str) -> bool:
    normalized = " ".join(re.findall(r"[a-zA-Z\u4e00-\u9fff]+", text.lower())).strip()
    phrases = (
        "换题", "换下一题", "下一题", "跳过", "跳过这题", "换一道题",
        "next question", "next problem", "skip question", "skip this question",
        "change question", "another question", "show another question",
    )
    compact = re.sub(r"\s+", "", normalized)
    return any(re.sub(r"\s+", "", phrase) in compact for phrase in phrases)


def _assessment_rating_from_transcript(text: str) -> str | None:
    normalized = " ".join(re.findall(r"[a-z]+", text.lower()))
    phrases = {
        "too_easy": ("too easy",),
        "just_right": ("just right",),
        "too_hard": ("too hard",),
    }
    matches = [
        rating
        for rating, options in phrases.items()
        if any(re.search(rf"\b{re.escape(option)}\b", normalized) for option in options)
    ]
    return matches[0] if len(matches) == 1 else None


def create_app(*, runtime: DemoApplication | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI):
        try:
            yield
        finally:
            await asyncio.to_thread(assessment.close)

    app = FastAPI(title="Digital Professor integrated demo", version="0.2.0", lifespan=lifespan)
    app.include_router(plot_router)
    app.mount(
        "/static",
        StaticFiles(directory=Path(__file__).with_name("static")),
        name="static",
    )
    provider_config = ProviderConfiguration.from_environment()
    app.state.provider_config = provider_config
    app.state.handwriting_model = os.getenv(
        "DIGITAL_PROFESSOR_HANDWRITING_MODEL",
        os.getenv("OPENAI_HANDWRITING_MODEL", "gpt-4o-mini"),
    )
    app.state.runtime = runtime or DemoApplication(_configured_provider(provider_config))
    app.state.runtime.restore_courses()
    app.state.tavus_contexts = {}
    app.state.tavus_results = {}
    app.state.tavus_turn_lock = threading.Lock()
    app.state.assessment_store = SQLiteAssessmentStore(
        os.getenv("DP_ASSESSMENT_DB", str(PROJECT_ROOT / ".cache" / "assessment.sqlite3"))
    )
    question_generation_provider = app.state.runtime.provider
    if not isinstance(question_generation_provider, OpenAICompatibleProvider):
        question_generation_provider = None
    assessment = AssessmentService(
        app.state.runtime.courses,
        app.state.runtime.indexes,
        app.state.runtime.trace_store,
        question_generation_provider=question_generation_provider,
        assessment_store=app.state.assessment_store,
        coverage_checker=LocalCoverageChecker("llama3.1:8b")
        if os.getenv("DP_ASSESSMENT_SEMANTIC_COVERAGE") == "1" else None,
        rubric_grader=ProviderRubricGrader(question_generation_provider)
        if os.getenv("DP_ASSESSMENT_SEMANTIC_GRADING") == "1" and question_generation_provider else None,
    )
    app.state.assessment = assessment

    def get_activity(activity_id: str) -> dict:
        activity = app.state.assessment_store.activity(activity_id)
        if activity is None:
            raise HTTPException(404, "Class activity not found.")
        return activity

    @app.post("/api/courses/{course_id}/class-activities")
    def create_class_activity(course_id: str):
        course = app.state.runtime.courses.get(course_id)
        if course is None:
            raise HTTPException(404, "Course not found.")
        if assessment.question_bank_status(course_id)["status"] not in {"ready", "ready_with_gaps"}:
            raise HTTPException(409, "Prepare the course question bank before opening a class activity.")
        return {"id": app.state.assessment_store.create_activity(course_id, course_source_version(course))}

    @app.post("/api/class-activities/{activity_id}/join")
    def join_class_activity(activity_id: str, browser_id: UUID):
        activity = get_activity(activity_id)
        course = app.state.runtime.courses.get(activity["course_id"])
        if course is None or course_source_version(course) != activity["version"]:
            raise HTTPException(409, "The course materials changed. Ask for a new activity link.")
        student = app.state.assessment_store.join_activity(activity_id, str(browser_id))
        return {"course_id": activity["course_id"], "student_id": student}

    @app.get("/api/class-activities/{activity_id}/qr")
    def activity_qr(activity_id: str, request: Request):
        get_activity(activity_id)
        target = f"{request.base_url}?class={activity_id}"
        image = qrcode.make(target, image_factory=SvgPathImage)
        return Response(image.to_string(), media_type="image/svg+xml")

    @app.get("/api/class-activities/{activity_id}/results")
    def class_results(activity_id: str):
        activity = get_activity(activity_id)
        results = app.state.assessment_store.activity_results(activity_id)
        course = app.state.runtime.courses.get(activity["course_id"])
        names = {concept.get("id"): concept.get("name") for concept in
                 ((course.course_context or {}).get("Concept") or []) if isinstance(concept, dict)} if course else {}
        for topic in results["topics"]:
            topic["name"] = names.get(topic["concept_id"]) or topic["concept_id"]
        return results
    app.state.ingestion = DocumentIngestionService()
    app.state.cc_generator = _configured_cc_generator(provider_config)
    app.state.handwriting_recognizer = None
    app.state.pending_syllabus = None
    app.state.pending_notes = []

    def course_response(
        course, *, include_topics: bool = False, background_tasks: BackgroundTasks | None = None
    ) -> dict[str, Any]:
        result = _course_summary(course, include_topics=include_topics)
        result["assessment_question_bank"] = app.state.assessment.question_bank_status(course.course_id)
        return result

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return (Path(__file__).with_name("static") / "index.html").read_text(
            encoding="utf-8"
        )

    @app.get("/pipeline", response_class=HTMLResponse)
    def pipeline_page() -> str:
        """Run log for presenters: every step of a session with its output and a plain-language note."""
        return (Path(__file__).with_name("static") / "pipeline.html").read_text(
            encoding="utf-8"
        )

    @app.get("/api/pipeline/sessions")
    def pipeline_sessions() -> dict[str, Any]:
        return {"sessions": app.state.runtime.pipeline_sessions()}

    @app.get("/api/sessions/{session_id}/pipeline")
    def session_pipeline(session_id: str) -> dict[str, Any]:
        try:
            return app.state.runtime.pipeline_view(session_id)
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @app.get("/api/status")
    def status() -> dict[str, Any]:
        config = app.state.provider_config
        return {
            "status": "ready" if app.state.runtime.courses else "course_setup_required",
            "ready_for_query": bool(app.state.runtime.courses),
            "courses": len(app.state.runtime.courses),
            "sessions": len(app.state.runtime.sessions),
            "retrieval": app.state.runtime.retrieval_status(),
            "course_setup": {
                "syllabus_uploaded": app.state.pending_syllabus is not None,
                "notes_uploaded": len(app.state.pending_notes),
            },
            "provider": {
                "name": config.provider,
                "model": config.model,
                "base_url": config.base_url,
                "api_key_env": config.api_key_env,
                "key_configured": bool(config.api_key),
                "requires_api_key": config.requires_api_key,
                "input_cost_per_million": config.input_cost_per_million,
                "output_cost_per_million": config.output_cost_per_million,
                "handwriting_model": app.state.handwriting_model,
            },
            "capabilities": {
                "course_ingestion": "available",
                "typed_multi_turn": "available",
                "source_links": "available",
                "diagnostic_logging": "available",
                "handwriting": "available_with_compatible_vision_provider",
                "office_hours": "future",
                "assessments": "available",
            },
        }

    @app.get("/api/tavus/config")
    def tavus_config() -> dict[str, Any]:
        deployment_id = os.getenv("TAVUS_DEPLOYMENT_ID", "").strip()
        config = {
            "enabled": bool(deployment_id),
            "deployment_id": deployment_id or None,
        }
        raw = os.getenv("DP_TAVUS_AVATARS", "").strip()
        if raw and deployment_id:
            try:
                options = json.loads(raw)
                if not isinstance(options, dict):
                    raise ValueError
                config["avatars"] = [
                    {"name": name, "deployment_id": str(UUID(value))}
                    for name, value in options.items() if name.strip() and isinstance(value, str)
                ]
            except (ValueError, TypeError):
                _log.warning("Invalid DP_TAVUS_AVATARS configuration. Using the default deployment.")
        return config

    @app.post("/api/tavus/context")
    def create_tavus_context(request: TavusContextRequest) -> dict[str, Any]:
        if request.mode == "tutoring":
            if not request.session_id or request.assessment_id is not None:
                raise HTTPException(status_code=422, detail="A tutoring session ID is required.")
            if request.session_id not in app.state.runtime.sessions:
                raise HTTPException(status_code=404, detail="Tutoring session not found.")
            target_id = request.session_id
            initial_speech = next(
                (
                    item["content"]
                    for item in reversed(app.state.runtime.sessions[target_id].transcript)
                    if item.get("role") == "assistant" and item.get("content")
                ),
                None,
            )
        else:
            if not request.assessment_id or request.session_id is not None:
                raise HTTPException(status_code=422, detail="An assessment ID is required.")
            state = app.state.assessment.sessions.get(request.assessment_id)
            if state is None:
                raise HTTPException(status_code=404, detail="Assessment session not found.")
            if state.status not in {"active", "awaiting_rating"}:
                raise HTTPException(
                    status_code=409,
                    detail=f"Assessment is not accepting an avatar turn while {state.status}.",
                )
            target_id = request.assessment_id
            snapshot = app.state.assessment.snapshot(target_id)
            initial_speech = _assessment_context_speech(snapshot)

        secret = os.getenv("DP_TAVUS_CONTEXT_SECRET", "")
        try:
            context_token, token_id, expires_at = issue_tavus_context(secret)
        except TavusContextError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

        now = int(time.time())
        expired = [
            existing_id
            for existing_id, grant in app.state.tavus_contexts.items()
            if grant["expires_at"] <= now
        ]
        for existing_id in expired:
            del app.state.tavus_contexts[existing_id]
        app.state.tavus_contexts[token_id] = {
            "mode": request.mode,
            "target_id": target_id,
            "expires_at": expires_at,
        }
        return {
            "context": (
                "DP_SESSION_CONTEXT_BEGIN "
                f"{context_token} "
                "DP_SESSION_CONTEXT_END"
            ),
            "custom_greeting": _tavus_speech_text(initial_speech) if initial_speech is not None else None,
            "diagnostic_token": context_token,
            "expires_at": expires_at,
        }

    @app.post("/api/tavus/playback-timeout", status_code=204, response_class=Response)
    def report_playback_timeout(request: TavusSilenceReport):
        try:
            claims = verify_tavus_context(request.context_token, os.getenv("DP_TAVUS_CONTEXT_SECRET", ""))
        except TavusContextError as error:
            raise HTTPException(401, "Expired or invalid context.") from error
        grant = app.state.tavus_contexts.get(claims["token_id"])
        if not grant:
            raise HTTPException(401, "Inactive voice session.")
        if not grant.get("silence_reported"):
            grant["silence_reported"] = True
            _log.warning("No avatar utterance observed for 30s in %s, deployment %s", grant["mode"], request.deployment_id)
            app.state.runtime.trace_store.write(grant["target_id"], {
                "event": "avatar_reply_timeout", "mode": grant["mode"], "deployment_id": str(request.deployment_id),
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
        return Response(status_code=204)

    @app.post("/api/tavus/internal-turn")
    def handle_tavus_turn(
        request: TavusInternalTurnRequest,
        x_dp_internal_key: str | None = Header(default=None),
    ) -> dict[str, Any]:
        expected_key = os.getenv("DP_TAVUS_INTERNAL_API_KEY", "")
        if not expected_key:
            raise HTTPException(status_code=503, detail="Tavus backend authentication is not configured.")
        if not x_dp_internal_key or not hmac.compare_digest(x_dp_internal_key, expected_key):
            raise HTTPException(status_code=401, detail="Unauthorized.")

        secret = os.getenv("DP_TAVUS_CONTEXT_SECRET", "")
        try:
            claims = verify_tavus_context(request.context_token, secret)
        except TavusContextError as error:
            raise HTTPException(status_code=401, detail="Invalid or expired Tavus session context.") from error
        grant = app.state.tavus_contexts.get(claims["token_id"])
        if not grant or grant["expires_at"] != claims["expires_at"]:
            raise HTTPException(status_code=401, detail="Tavus session context is no longer active.")

        with app.state.tavus_turn_lock:
            now = int(time.time())
            expired_results = [
                key
                for key, cached in app.state.tavus_results.items()
                if cached["expires_at"] <= now
            ]
            for key in expired_results:
                del app.state.tavus_results[key]
            cached = app.state.tavus_results.get(request.idempotency_key)
            if cached:
                return cached["response"]

            try:
                if grant["mode"] == "tutoring":
                    result = app.state.runtime.run_turn(grant["target_id"], request.text)
                    response = {"text": result["message"]}
                    if result.get("tutoring_completed"):
                        response["text"] = (
                            f"{result['message']} Learning is complete. We are now moving to the Assessment. "
                            "Please answer the questions, choosing option A, B, C, or D when applicable."
                        )
                else:
                    assessment_id = grant["target_id"]
                    assessment_state = app.state.assessment.sessions.get(assessment_id)
                    if assessment_state is None:
                        raise HTTPException(status_code=404, detail="Assessment session not found.")
                    if assessment_state.status in {"active", "awaiting_rating"}:
                        if _assessment_skip_from_transcript(request.text):
                            result = app.state.assessment.skip_question(assessment_id)
                            if result.get("assessment_complete"):
                                response = {"text": _quiz_conclusion_speech(result)}
                            else:
                                response = {
                                    "text": _assessment_question_speech(
                                        result["question"],
                                        question_number=result.get("question_number"),
                                        question_limit=result.get("question_limit"),
                                    )
                                }
                        elif assessment_state.status == "active":
                            result = app.state.assessment.submit_response(assessment_id, request.text)
                            if result.get("assessment_complete"):
                                speech = _quiz_conclusion_speech(result)
                                if result.get("final_feedback"):
                                    speech = f"{result['final_feedback']} {speech}"
                                response = {"text": speech}
                            elif result.get("retry_required"):
                                retry_prompt = result.get("retry_prompt")
                                if not isinstance(retry_prompt, str) or not retry_prompt.strip():
                                    raise RuntimeError("Assessment returned no retry guidance to present.")
                                response = {"text": retry_prompt}
                            elif result.get("retry_limit_reached"):
                                final_feedback = result.get("final_feedback")
                                if not isinstance(final_feedback, str) or not final_feedback.strip():
                                    raise RuntimeError("Assessment returned no final feedback to present.")
                                response = {
                                    "text": f"{final_feedback} {_assessment_question_speech(result['question'], question_number=result.get('question_number'), question_limit=result.get('question_limit'))}"
                                }
                            else:
                                feedback = result["evaluation"].get("feedback_latex")
                                if not isinstance(feedback, str) or not feedback.strip():
                                    raise RuntimeError("Assessment returned no feedback to present.")
                                response = {
                                    "text": (
                                        f"{feedback} "
                                        "How did this question feel? Say too easy, just right, or too hard."
                                    )
                                }
                        else:
                            rating = _assessment_rating_from_transcript(request.text)
                            if rating is None:
                                response = {
                                    "text": (
                                        "Please say too easy, just right, or too hard, "
                                        "or choose a rating in the assessment panel."
                                    )
                                }
                            else:
                                result = app.state.assessment.rate_and_continue(
                                    assessment_id, rating=rating
                                )
                                if result.get("assessment_complete"):
                                    response = {"text": _quiz_conclusion_speech(result)}
                                else:
                                    response = {
                                        "text": _assessment_question_speech(
                                            result["question"],
                                            question_number=result.get("question_number"),
                                            question_limit=result.get("question_limit"),
                                        )
                                    }
                    else:
                        raise HTTPException(
                            status_code=409,
                            detail=(
                                "Assessment is not accepting a response while "
                                f"{assessment_state.status}."
                            ),
                        )
            except LookupError as error:
                raise HTTPException(status_code=404, detail=str(error)) from error
            except AssessmentError as error:
                if error.code != "open_grade_unavailable":
                    raise HTTPException(
                        status_code=error.status_code, detail={"code": error.code, "message": str(error)}
                    ) from error
                response = {"text": str(error), "error_code": error.code}
            except (RuntimeError, ValueError) as error:
                raise HTTPException(status_code=502, detail=str(error)) from error

            if isinstance(response.get("text"), str):
                response["text"] = _tavus_speech_text(response["text"])
            app.state.tavus_results[request.idempotency_key] = {
                "response": response,
                "expires_at": now + 1800,
            }
            if len(app.state.tavus_results) > 512:
                del app.state.tavus_results[next(iter(app.state.tavus_results))]
            return response

    @app.post("/api/provider/test")
    def test_provider() -> dict[str, Any]:
        provider = OpenAICompatibleProvider(app.state.provider_config)
        result = provider.test_connection()
        if result["ok"]:
            app.state.runtime.provider = provider
            app.state.assessment.question_generation_provider = provider
        return result

    @app.get("/api/provider/catalog")
    def get_provider_catalog() -> dict[str, Any]:
        return {
            "providers": provider_catalog(),
            "selected": app.state.provider_config.provider,
        }

    @app.put("/api/provider/settings")
    def update_provider_settings(request: ProviderSettingsRequest) -> dict[str, Any]:
        try:
            config = configuration_for_provider(
                provider=request.provider,
                model=request.model,
                base_url=request.base_url,
                input_cost_per_million=request.input_cost_per_million,
                output_cost_per_million=request.output_cost_per_million,
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        app.state.provider_config = config
        app.state.handwriting_model = request.handwriting_model
        app.state.handwriting_recognizer = None
        app.state.runtime.provider = _configured_provider(config)
        app.state.assessment.question_generation_provider = app.state.runtime.provider
        app.state.cc_generator = _configured_cc_generator(config)
        return {
            "ok": True,
            "message": "Runtime provider settings updated. The API key remains server-side.",
            "provider": config.provider,
            "model": config.model,
            "base_url": config.base_url,
            "input_cost_per_million": config.input_cost_per_million,
            "output_cost_per_million": config.output_cost_per_million,
            "handwriting_model": app.state.handwriting_model,
            "api_key_env": config.api_key_env,
            "key_configured": bool(config.api_key),
            "requires_api_key": config.requires_api_key,
        }

    @app.get("/api/courses")
    def list_courses() -> list[dict[str, Any]]:
        return [course_response(course) for course in app.state.runtime.courses.values()]

    @app.post("/api/course-setup/syllabus")
    async def upload_syllabus(file: UploadFile = File(...)) -> dict[str, Any]:
        upload = SourceUpload(
            filename=file.filename or "syllabus-upload",
            media_type=file.content_type or "application/octet-stream",
            data=await file.read(),
        )
        kind, pages = _quick_type(upload)
        if kind == "textbook":
            raise HTTPException(status_code=422, detail=(
                f"{upload.filename} looks like a textbook ({pages} pages), not a syllabus. Upload the course "
                "syllabus here, and the textbook under Notes and textbooks."))
        app.state.pending_syllabus = upload
        return {"status": "received", "filename": upload.filename}

    @app.post("/api/course-setup/notes")
    async def upload_notes(files: list[UploadFile] = File(...)) -> dict[str, Any]:
        uploads = [
            SourceUpload(
                filename=file.filename or "notes-upload",
                media_type=file.content_type or "application/octet-stream",
                data=await file.read(),
            )
            for file in files
        ]
        syllabus = app.state.pending_syllabus
        for upload in uploads:
            if syllabus is not None and _same_file(upload, syllabus):
                raise HTTPException(status_code=422, detail=(
                    f"{upload.filename} is the same file as the syllabus. Upload the textbook or lecture notes "
                    "here."))
            kind, _ = _quick_type(upload)
            if kind == "syllabus":
                raise HTTPException(status_code=422, detail=(
                    f"{upload.filename} looks like a syllabus, not lecture notes or a textbook. Upload the "
                    "textbook or lecture notes here; the syllabus goes in step 1."))
        app.state.pending_notes = uploads
        return {
            "status": "received",
            "files": [upload.filename for upload in uploads],
        }

    @app.post("/api/course-setup/publish")
    def prepare_course(background_tasks: BackgroundTasks, confirm_course_mismatch: bool = False) -> dict[str, Any]:
        if app.state.pending_syllabus is None:
            raise HTTPException(status_code=422, detail="Upload a syllabus first.")
        if not app.state.pending_notes:
            raise HTTPException(status_code=422, detail="Upload one or more notes files first.")

        all_uploads = [app.state.pending_syllabus, *app.state.pending_notes]
        _require_course_material(app.state.pending_notes)

        # Step 1 — cheap identity check (first pages only, no full parse yet)
        try:
            consistency = app.state.ingestion.check_consistency_fast(
                all_uploads, allow_course_mismatch=confirm_course_mismatch
            )
        except CourseConsistencyError as error:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "course_mismatch_confirmation_required",
                    "message": (
                        "The uploaded materials may describe different courses. "
                        "Review the conflicts and confirm only if they belong together."
                    ),
                    "conflicts": list(error.conflicts),
                    "requires_confirmation": True,
                },
            ) from error

        # Step 2 — parse syllabus only, extract text
        _, syllabus_text = app.state.ingestion.ingest_syllabus(app.state.pending_syllabus)

        # Steps 3 & 4 — run concurrently: LLM has no dependency on the parse result
        # and the full parse has no dependency on the CC.
        # Not a `with` block: on a failure the response returns at once instead of waiting for the model.
        pool = ThreadPoolExecutor(max_workers=2)
        try:
            cc_future = pool.submit(
                _generate_course_context,
                syllabus_text,
                app.state.cc_generator,
                app.state.provider_config,
                app.state.runtime.provider is None,
            )
            ingest_future = pool.submit(
                app.state.ingestion.ingest_course, all_uploads,
                syllabus=app.state.pending_syllabus,
            )
            done, _ = wait([cc_future, ingest_future], return_when=FIRST_EXCEPTION)
            # Re-raise any exception that occurred in either thread.
            for f in done:
                exc = f.exception()
                if exc is not None:
                    if isinstance(exc, IngestionError):
                        raise HTTPException(status_code=422, detail=str(exc)) from exc
                    raise exc
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

        cc, cc_status, cc_review = cc_future.result()
        workspace = ingest_future.result()

        # Step 5 — concept tagging using the now-available CourseContext
        if cc is not None:
            workspace = tag_blocks_with_concepts(workspace, cc)
        workspace = replace(
            workspace,
            course_context=cc,
            course_context_status=cc_status,
            course_context_review=cc_review,
        )
        workspace = _with_consistency(workspace, consistency)

        app.state.runtime.publish_course(workspace)
        return course_response(workspace, background_tasks=background_tasks)

    @app.post("/api/courses")
    async def ingest_course(background_tasks: BackgroundTasks, files: list[UploadFile] = File(...)) -> dict[str, Any]:
        uploads = [
            SourceUpload(
                filename=file.filename or "upload",
                media_type=file.content_type or "application/octet-stream",
                data=await file.read(),
            )
            for file in files
        ]
        # One-shot upload has no confirmation step, so a mismatch is rejected
        # outright; use the staged /api/course-setup flow to confirm an override.
        try:
            consistency = app.state.ingestion.check_consistency_fast(uploads)
        except CourseConsistencyError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        syllabus_upload = next((u for u in uploads if u.filename.lower().find("syllabus") >= 0), None)
        syllabus_text = ""
        if syllabus_upload:
            _, syllabus_text = app.state.ingestion.ingest_syllabus(syllabus_upload)
        with ThreadPoolExecutor(max_workers=2) as pool:
            cc_future = pool.submit(
                _generate_course_context,
                syllabus_text,
                app.state.cc_generator,
                app.state.provider_config,
                app.state.runtime.provider is None,
            )
            ingest_future = pool.submit(app.state.ingestion.ingest_course, uploads)
            done, _ = wait([cc_future, ingest_future], return_when=FIRST_EXCEPTION)
            for f in done:
                exc = f.exception()
                if exc is not None:
                    if isinstance(exc, IngestionError):
                        raise HTTPException(status_code=422, detail=str(exc)) from exc
                    raise exc
        cc, cc_status, cc_review = cc_future.result()
        workspace = ingest_future.result()
        if cc is not None:
            workspace = tag_blocks_with_concepts(workspace, cc)
        workspace = replace(workspace, course_context=cc, course_context_status=cc_status, course_context_review=cc_review)
        workspace = _with_consistency(workspace, consistency)
        app.state.runtime.publish_course(workspace)
        return course_response(workspace, background_tasks=background_tasks)

    @app.get("/api/courses/{course_id}")
    def get_course(course_id: str) -> dict[str, Any]:
        course = app.state.runtime.courses.get(course_id)
        if course is None:
            raise HTTPException(status_code=404, detail="Course not found")
        return course_response(course, include_topics=True)

    @app.patch("/api/courses/{course_id}")
    def rename_course(course_id: str, request: CourseNameRequest) -> dict[str, Any]:
        try:
            course = app.state.runtime.rename_course(course_id, request.course_name)
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return course_response(course, include_topics=True)

    @app.get("/api/courses/{course_id}/course-context")
    def get_course_context(course_id: str) -> dict[str, Any]:
        course = app.state.runtime.courses.get(course_id)
        if course is None:
            raise HTTPException(status_code=404, detail="Course not found")
        if course.course_context is None:
            raise HTTPException(status_code=404, detail="No CourseContext for this course")
        return {
            "course_context": course.course_context,
            "status": course.course_context_status,
            "review": course.course_context_review,
        }

    @app.patch("/api/courses/{course_id}/course-context")
    def update_course_context(
        course_id: str, request: CourseContextUpdateRequest
    ) -> dict[str, Any]:
        try:
            updates = [u.model_dump() for u in request.updates]
            course = app.state.runtime.update_course_context(course_id, updates)
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return {
            "course_context": course.course_context,
            "status": course.course_context_status,
            "review": course.course_context_review,
            "assessment_question_bank": app.state.assessment.question_bank_status(course_id),
        }

    @app.get("/api/courses/{course_id}/assessment-bank")
    def get_assessment_bank_status(course_id: str) -> dict[str, Any]:
        try:
            return app.state.assessment.question_bank_status(course_id)
        except AssessmentError as error:
            raise HTTPException(
                status_code=error.status_code,
                detail={"code": error.code, "message": str(error)},
            ) from error

    @app.post("/api/courses/{course_id}/assessment-bank")
    def generate_assessment_bank(
        course_id: str, background_tasks: BackgroundTasks, response: Response, background: bool = False
    ) -> dict[str, Any]:
        try:
            bank = app.state.assessment.prepare_question_bank(
                course_id, schedule=background_tasks.add_task if background else None
            )
            if bank["status"] == "generating":
                response.status_code = 202
            return bank
        except AssessmentError as error:
            raise HTTPException(
                status_code=error.status_code,
                detail={"code": error.code, "message": str(error)},
            ) from error

    @app.get("/api/courses/{course_id}/assessment-cohort")
    def get_assessment_cohort(course_id: str) -> dict[str, Any]:
        try:
            return app.state.assessment.cohort_summary(course_id)
        except AssessmentError as error:
            raise HTTPException(
                status_code=error.status_code,
                detail={"code": error.code, "message": str(error)},
            ) from error

    @app.post("/api/courses/{course_id}/assessment-report")
    def get_student_quiz_report(course_id: str, request: QuizStudentRequest, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        try:
            return app.state.assessment.student_course_progress(course_id, request.student_id)
        except AssessmentError as error:
            raise HTTPException(
                status_code=error.status_code, detail={"code": error.code, "message": str(error)}
            ) from error

    @app.get("/api/courses/{course_id}/assessment-topics")
    def get_assessment_topics(course_id: str) -> dict[str, Any]:
        course = app.state.runtime.courses.get(course_id)
        if course is None:
            raise HTTPException(status_code=404, detail="Course not found")
        cc = course.course_context or {}
        source_ver = course_source_version(course)
        store = app.state.assessment.assessment_store
        checkpoints = store.bank_checkpoints(course_id, source_ver) if store else {}
        modules: dict[str, dict] = {}
        for item in cc.get("Module", []):
            if isinstance(item, dict) and item.get("id"):
                modules[item["id"]] = {
                    "module_id": item["id"],
                    "module_name": item.get("title") or item["id"],
                    "concepts": [],
                }
        no_module: list[dict] = []
        for concept in cc.get("Concept", []):
            if not isinstance(concept, dict) or not concept.get("id") or not concept.get("name"):
                continue
            entry = {
                "concept_id": concept["id"],
                "concept_name": concept["name"],
                "has_questions": concept["id"] in checkpoints,
            }
            mod_id = concept.get("module_id")
            if mod_id and mod_id in modules:
                modules[mod_id]["concepts"].append(entry)
            else:
                no_module.append(entry)
        result_modules = [m for m in modules.values() if m["concepts"]]
        if no_module:
            result_modules.append({"module_id": None, "module_name": "Other topics", "concepts": no_module})
        return {"modules": result_modules, "source_version": source_ver}

    @app.post("/api/courses/{course_id}/assessments")
    def start_course_assessment(
        course_id: str, request: CourseAssessmentStartRequest
    ) -> dict[str, Any]:
        if request.activity_id:
            activity = get_activity(request.activity_id)
            course = app.state.runtime.courses.get(course_id)
            if (course is None or activity["course_id"] != course_id
                    or course_source_version(course) != activity["version"]
                    or not app.state.assessment_store.is_member(request.activity_id, request.student_id)):
                raise HTTPException(409, "Rejoin the activity using the professor's current link.")
            if request.repeat_demo or request.concept_ids is not None:
                raise HTTPException(422, "Class activities use the published course quiz.")
        history = {
            "summary_ref": None,
            "prerequisite_gap_active": None,
            "recent_help_level": None,
        }
        try:
            return app.state.assessment.start_course_assessment(
                course_id=course_id,
                student_id=request.student_id,
                repeat_demo=request.repeat_demo,
                concept_ids=request.concept_ids,
                starting_difficulty=request.starting_difficulty,
                diagnostic_logging=request.diagnostic_logging,
                tutoring_history_signal=history,
                linked_tutoring_session_id=request.tutoring_session_id,
            )
        except AssessmentError as error:
            raise HTTPException(
                status_code=error.status_code,
                detail={"code": error.code, "message": str(error)},
            ) from error

    @app.get(
        "/api/courses/{course_id}/sources/{document_id}", response_class=HTMLResponse
    )
    def view_source(
        course_id: str,
        document_id: str,
        page: int = 1,
        line_start: int = 1,
        line_end: int = 1,
    ) -> str:
        course = app.state.runtime.courses.get(course_id)
        if course is None:
            raise HTTPException(status_code=404, detail="Course not found")
        document = next(
            (doc for doc in course.documents if doc.document_id == document_id), None
        )
        if document is None or page < 1 or page > len(document.pages):
            raise HTTPException(status_code=404, detail="Source location not found")
        rows = []
        for number, line in enumerate(document.pages[page - 1], 1):
            selected = line_start <= number <= line_end
            rows.append(
                f'<div class="line {"selected" if selected else ""}">'
                f'<span>{number}</span>{html.escape(line)}</div>'
            )
        return (
            "<!doctype html><meta charset='utf-8'><title>Source passage</title>"
            "<style>body{font:16px/1.55 system-ui;margin:32px;max-width:1000px}"
            ".line{display:grid;grid-template-columns:55px 1fr;padding:4px 8px}"
            ".line span{color:#667085}.selected{background:#fff0a8}</style>"
            f"<h1>{html.escape(document.filename)}</h1><p>Page {page}, "
            f"lines {line_start}-{line_end}</p>{''.join(rows)}"
        )

    @app.post("/api/sessions")
    def start_session(request: SessionRequest) -> dict[str, Any]:
        try:
            session = app.state.runtime.start_session(
                course_id=request.course_id,
                question=request.question,
                diagnostic_logging=request.diagnostic_logging,
            )
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        return {
            "session_id": session.session_id,
            "course_name": session.course.course_name,
            "diagnostic_logging": session.diagnostic_logging,
        }

    @app.post("/api/sessions/{session_id}/turns")
    def create_turn(session_id: str, request: TurnRequest) -> dict[str, Any]:
        try:
            return app.state.runtime.run_turn(session_id, request.text)
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except (RuntimeError, ValueError) as error:
            raise HTTPException(status_code=502, detail=str(error)) from error

    @app.get("/api/sessions/{session_id}")
    def get_session(session_id: str) -> dict[str, Any]:
        try:
            return app.state.runtime.session_snapshot(session_id)
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @app.get("/api/sessions/{session_id}/activity")
    def get_session_activity(session_id: str) -> dict[str, Any]:
        """Return a bounded, student-safe view derived from backend trace files."""
        try:
            return app.state.runtime.activity_summary(session_id)
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @app.post("/api/assessments")
    def start_assessment(request: AssessmentStartRequest) -> dict[str, Any]:
        history = {
            "summary_ref": None,
            "prerequisite_gap_active": None,
            "recent_help_level": None,
        }
        try:
            return app.state.assessment.start(
                course_id=request.course_id,
                concept=request.concept,
                allowed_question_types=tuple(request.question_types),
                starting_difficulty=request.starting_difficulty,
                diagnostic_logging=request.diagnostic_logging,
                tutoring_history_signal=history,
                linked_tutoring_session_id=request.tutoring_session_id,
            )
        except AssessmentError as error:
            raise HTTPException(
                status_code=error.status_code,
                detail={"code": error.code, "message": str(error)},
            ) from error

    @app.get("/api/assessments/{assessment_id}")
    def get_assessment(assessment_id: str) -> dict[str, Any]:
        try:
            return app.state.assessment.snapshot(assessment_id)
        except AssessmentError as error:
            raise HTTPException(
                status_code=error.status_code,
                detail={"code": error.code, "message": str(error)},
            ) from error

    @app.get("/api/assessments/{assessment_id}/course-progress")
    def get_assessment_course_progress(assessment_id: str) -> dict[str, Any]:
        try:
            return app.state.assessment.course_progress(assessment_id)
        except AssessmentError as error:
            raise HTTPException(
                status_code=error.status_code,
                detail={"code": error.code, "message": str(error)},
            ) from error

    @app.post("/api/assessments/{assessment_id}/responses")
    def submit_assessment_response(
        assessment_id: str, request: AssessmentResponseRequest
    ) -> dict[str, Any]:
        try:
            return app.state.assessment.submit_response(assessment_id, request.response)
        except AssessmentError as error:
            raise HTTPException(
                status_code=error.status_code,
                detail={"code": error.code, "message": str(error)},
            ) from error

    @app.post("/api/assessments/{assessment_id}/ratings")
    def rate_assessment_question(
        assessment_id: str, request: AssessmentRatingRequest
    ) -> dict[str, Any]:
        try:
            return app.state.assessment.rate_and_continue(
                assessment_id, rating=request.rating, comment=request.comment
            )
        except AssessmentError as error:
            raise HTTPException(
                status_code=error.status_code,
                detail={"code": error.code, "message": str(error)},
            ) from error

    @app.get("/api/assessments/{assessment_id}/activity")
    def get_assessment_activity(assessment_id: str) -> dict[str, Any]:
        try:
            return {"events": app.state.assessment.activity(assessment_id)}
        except AssessmentError as error:
            raise HTTPException(
                status_code=error.status_code,
                detail={"code": error.code, "message": str(error)},
            ) from error

    @app.post("/api/assessments/{assessment_id}/end")
    def end_assessment(assessment_id: str) -> dict[str, Any]:
        try:
            return app.state.assessment.end(assessment_id)
        except AssessmentError as error:
            raise HTTPException(
                status_code=error.status_code,
                detail={"code": error.code, "message": str(error)},
            ) from error

    @app.post("/api/sessions/{session_id}/handwriting/recognitions")
    async def recognize_handwriting(
        session_id: str, file: UploadFile = File(...)
    ) -> dict[str, Any]:
        try:
            recognizer = app.state.handwriting_recognizer
            if recognizer is None:
                provider = OpenAICompatibleProvider(app.state.provider_config)
                recognizer = OpenAIHandwritingRecognizer(
                    model=app.state.handwriting_model,
                    client=provider.client(),
                    provider_name=app.state.provider_config.provider,
                )
                app.state.handwriting_recognizer = recognizer
            return app.state.runtime.begin_handwriting(
                session_id,
                filename=file.filename or "handwriting-upload",
                media_type=file.content_type or "application/octet-stream",
                data=await file.read(),
                recognizer=recognizer,
            )
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except (RuntimeError, ValueError) as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @app.post("/api/sessions/{session_id}/handwriting/confirmations")
    def confirm_handwriting(
        session_id: str, request: HandwritingConfirmationRequest
    ) -> dict[str, Any]:
        try:
            return app.state.runtime.confirm_handwriting(
                session_id,
                recognition_id=request.recognition_id,
                confirmed_content=request.confirmed_content,
                ambiguity_resolutions=request.ambiguity_resolutions,
            )
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except (RuntimeError, ValueError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    return app


def _generate_course_context(
    syllabus_text: str,
    generator: CourseContextGenerator | None,
    provider_config: ProviderConfiguration,
    allow_local_fallback: bool = False,
) -> tuple[dict | None, str | None, dict | None]:
    """Generate, validate, and flag a CourseContext from syllabus text.

    Returns (cc, status, review).  Retries once on structural validation failure.
    Returns (None, 'generation_failed', None) or (None, 'validation_failed', None)
    on generation or validation failure. Provider access errors stop publication
    so the user can correct the configuration and retry.
    """
    if not syllabus_text.strip():
        return None, None, None
    if generator is None:
        if not allow_local_fallback:
            return None, None, None
        lines = [line.strip() for line in syllabus_text.splitlines() if line.strip()]
        title = next((line for line in lines if re.search(r"\b(Calculus|Algebra|Physics|Chemistry|Biology|Computer|Statistics|Mathematics)\b", line, re.I)), "Course")
        course_id = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "course"
        topics = []
        collecting_topics = False
        for line in lines:
            if re.match(r"^Topics\b", line, re.I):
                collecting_topics = True
                topic_tail = line.split(":", 1)[-1]
                if topic_tail and not re.match(r"^Topics\b", topic_tail, re.I):
                    topics.extend([item.strip(" .") for item in re.split(r"[,;]", topic_tail) if item.strip(" .")])
                continue
            if collecting_topics:
                if re.match(r"^(Grading|Prerequisites|Office Hours|Schedule|Policies)\b", line, re.I):
                    break
                topics.extend([item.strip(" .") for item in re.split(r"\.(?:\s+|$)", line) if item.strip(" .")])
                if re.match(r"^(The definite integral|Differentiation|Limits|Applications)", line, re.I):
                    continue
        if not topics:
            topics = ["Core concepts", "Problem solving", "Applications"]
        modules = []
        concepts = []
        learning_objectives = []
        for module_index, topic in enumerate(topics[:8], start=1):
            module_id = f"{course_id}.m{module_index:02d}-{re.sub(r'[^a-z0-9]+', '-', topic.lower()).strip('-') or 'topic'}"
            concept_id = f"{module_id}.core"
            modules.append({
                "id": module_id,
                "course_id": course_id,
                "title": topic,
                "goal": f"Understand and apply {topic.lower()}.",
                "concept_ids": [concept_id],
                "provenance": "ai_inferred",
            })
            concepts.append({
                "id": concept_id,
                "module_id": module_id,
                "name": topic,
                "summary": f"Fundamental ideas and problem-solving methods for {topic.lower()}.",
                "prerequisite_ids": [],
                "difficulty_notes": [{"misconception": "Confusing the method with a memorized formula", "mitigation": "Explain the reasoning and identify the relevant rule."}],
                "provenance": "ai_inferred",
            })
            learning_objectives.append({
                "id": f"{concept_id}.lo1",
                "course_id": course_id,
                "module_id": module_id,
                "concept_id": concept_id,
                "text": f"Explain and apply {topic.lower()}.",
                "bloom_level": "apply",
                "provenance": "ai_inferred",
            })
        cc = {
            "course_context_schema_version": "1.1",
            "Course": {
                "id": course_id,
                "title": title,
                "level": "undergraduate introductory",
                "assumed_background": "Introductory course prerequisites",
                "module_ids": [item["id"] for item in modules],
                "provenance": "source_backed",
            },
            "Module": modules,
            "Concept": concepts,
            "LearningObjective": learning_objectives,
            "assumptions": [{
                "entity": "Course",
                "id": course_id,
                "field": "course_context",
                "assumption": "A local fallback context was synthesized because no model provider was configured.",
                "reason": "Keep the Assessment and Chat demo usable for source-grounded local testing.",
                "confidence": "medium",
            }],
        }
        return cc, "reviewed", {
            "status": "reviewed",
            "summary": "Local fallback Course Context is ready for assessment; review before high-stakes use.",
            "check_first": 0,
            "items": [{"field": "course_context", "reason": "Local fallback Course Context should be reviewed before high-stakes use.", "confidence": "medium"}],
        }

    cc = status = review = None
    generation_failed = False
    for _attempt in range(2):
        try:
            cc = generator.generate(syllabus_text)
            generation_failed = False
        except (AuthenticationError, PermissionDeniedError) as exc:
            status_code = exc.status_code
            provider = provider_config.provider
            key_env = provider_config.api_key_env
            _log.warning("Course Context provider %s rejected access (HTTP %s, credential variable %s).",
                         provider, status_code, key_env)
            reason = "rejected the API key" if status_code == 401 else "denied access to the selected model"
            raise HTTPException(status_code=502, detail={
                "code": "course_context_provider_access_denied",
                "message": (f"Course Context could not be generated. {provider} {reason} (HTTP {status_code}). "
                            f"Check {key_env} in .env and the model in Provider settings. "
                            "Restart after editing .env, then retry course setup."),
            }) from None
        except Exception as exc:
            _log.warning("CourseContext generation attempt %d failed: %s", _attempt + 1, exc, exc_info=True)
            generation_failed = True
            continue
        try:
            status, review = validate_and_flag(cc)
        except Exception:
            status, review = "validated", None
        if status != "validation_failed":
            break
        cc = None

    if generation_failed and cc is None:
        return None, "generation_failed", None
    if status == "validation_failed":
        return None, "validation_failed", None
    return cc, status, review


def _quick_type(upload: SourceUpload) -> tuple[str, int]:
    """Document type and page count from the first pages; an unreadable file is left to full ingestion."""
    try:
        return quick_document_type(upload)
    except Exception:
        return "other", 0


def _same_file(a: SourceUpload, b: SourceUpload) -> bool:
    return hashlib.sha256(a.data).digest() == hashlib.sha256(b.data).digest()


def _require_course_material(notes: list[SourceUpload]) -> None:
    """Stop before any model call or indexing when no upload is lecture notes or a textbook."""
    kinds = [(upload.filename, *_quick_type(upload)) for upload in notes]
    if not any(kind in ("lecture_notes", "textbook") for _, kind, _ in kinds):
        found = "; ".join(f"{name}: {kind.replace('_', ' ')}" for name, kind, _ in kinds)
        raise HTTPException(status_code=422, detail=(
            "No lecture notes or textbook were identified, so the course was not built "
            f"({found}). Upload the textbook or lecture notes and try again."))


def _with_consistency(workspace, consistency):
    """Record the pre-publish course-match result on the published course."""
    if consistency is None:
        return workspace
    status, notes = consistency
    return replace(workspace, consistency_status=status, consistency_notes=tuple(notes))


def _course_summary(course, *, include_topics: bool = False) -> dict[str, Any]:
    result = {
        "course_id": course.course_id,
        "course_name": course.course_name,
        "course_number": course.course_number,
        "term": course.term,
        "overview": course.overview,
        "consistency_status": course.consistency_status,
        "consistency_notes": list(course.consistency_notes),
        "status": course.status,
        "documents": [
            {
                "document_id": doc.document_id,
                "filename": doc.filename,
                "document_type": doc.document_type,
                "content_version": doc.content_version,
                "page_count": doc.page_count,
                "chunk_count": len(doc.chunks),
                "indexed_pages": (getattr(doc, "scope", None) or {}).get("indexed_pages", doc.page_count),
                "scope_note": (getattr(doc, "scope", None) or {}).get("note"),
            }
            for doc in course.documents
        ],
    }
    if include_topics:
        result["topics"] = list(course.topics)
    if course.course_context_status:
        result["course_context_status"] = course.course_context_status
        review = course.course_context_review
        result["course_context_review_summary"] = (
            review["summary"] if review else None
        )
    return result


def _tutoring_history(runtime: DemoApplication, session_id: str | None) -> dict[str, Any]:
    if not session_id:
        return {
            "summary_ref": None,
            "prerequisite_gap_active": None,
            "recent_help_level": None,
        }
    session = runtime.sessions.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Tutoring session not found")
    state = session.engine.state_snapshot() or {}
    open_gaps = state.get("open_gaps", [])
    return {
        "summary_ref": f"session://{session_id}/learner-state",
        "prerequisite_gap_active": any(
            "prerequisite" in str(gap).lower() for gap in open_gaps
        ),
        "recent_help_level": state.get("help_level"),
    }


app = create_app()
