"""FastAPI entry point for the integrated Digital Professor demo."""

from __future__ import annotations

import hashlib
import html
import logging
import os
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_EXCEPTION
from pathlib import Path
from typing import Any, Literal

_log = logging.getLogger(__name__)

from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field

<<<<<<< HEAD
from dataclasses import replace

from digital_professor.course_context.generator import (
    CourseContextGenerationError,
    CourseContextGenerator,
    validate_and_flag,
)
=======
from digital_professor.assessment import AssessmentError, AssessmentService
>>>>>>> ec84103 (JDP-57: Add adaptive assessment module)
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
from digital_professor.interaction import OpenAIHandwritingRecognizer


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


<<<<<<< HEAD
class CourseContextFieldUpdate(BaseModel):
    entity: str
    id: str
    field: str
    value: Any


class CourseContextUpdateRequest(BaseModel):
    updates: list[CourseContextFieldUpdate]
=======
class AssessmentStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    course_id: str = Field(min_length=1)
    concept: str = Field(min_length=1, max_length=300)
    question_types: list[Literal["multiple_choice", "true_false", "open_ended"]] = Field(min_length=1)
    starting_difficulty: int = Field(default=2, ge=1, le=5)
    tutoring_session_id: str | None = None
    diagnostic_logging: bool = False


class AssessmentResponseRequest(BaseModel):
    response: str = Field(min_length=1, max_length=30_000)


class AssessmentRatingRequest(BaseModel):
    rating: Literal["too_easy", "just_right", "too_hard"]
    comment: str | None = Field(default=None, max_length=1000)
>>>>>>> ec84103 (JDP-57: Add adaptive assessment module)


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


def create_app(*, runtime: DemoApplication | None = None) -> FastAPI:
    app = FastAPI(title="Digital Professor integrated demo", version="0.2.0")
    provider_config = ProviderConfiguration.from_environment()
    app.state.provider_config = provider_config
    app.state.handwriting_model = os.getenv(
        "DIGITAL_PROFESSOR_HANDWRITING_MODEL",
        os.getenv("OPENAI_HANDWRITING_MODEL", "gpt-4o-mini"),
    )
    app.state.runtime = runtime or DemoApplication(_configured_provider(provider_config))
<<<<<<< HEAD
    if runtime is None:
        app.state.runtime.restore_courses()      # only with DP_KEEP_COURSES=1 (local development)
=======
    app.state.assessment = AssessmentService(
        app.state.runtime.courses,
        app.state.runtime.indexes,
        app.state.runtime.trace_store,
    )
>>>>>>> ec84103 (JDP-57: Add adaptive assessment module)
    app.state.ingestion = DocumentIngestionService()
    app.state.cc_generator = _configured_cc_generator(provider_config)
    app.state.handwriting_recognizer = None
    app.state.pending_syllabus = None
    app.state.pending_notes = []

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

    @app.post("/api/provider/test")
    def test_provider() -> dict[str, Any]:
        provider = OpenAICompatibleProvider(app.state.provider_config)
        result = provider.test_connection()
        if result["ok"]:
            app.state.runtime.provider = provider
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
        return [_course_summary(course) for course in app.state.runtime.courses.values()]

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
    def prepare_course(confirm_course_mismatch: bool = False) -> dict[str, Any]:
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
                _generate_course_context, syllabus_text, app.state.cc_generator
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
        return _course_summary(workspace)

    @app.post("/api/courses")
    async def ingest_course(files: list[UploadFile] = File(...)) -> dict[str, Any]:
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
                _generate_course_context, syllabus_text, app.state.cc_generator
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
        return _course_summary(workspace)

    @app.get("/api/courses/{course_id}")
    def get_course(course_id: str) -> dict[str, Any]:
        course = app.state.runtime.courses.get(course_id)
        if course is None:
            raise HTTPException(status_code=404, detail="Course not found")
        return _course_summary(course, include_topics=True)

    @app.patch("/api/courses/{course_id}")
    def rename_course(course_id: str, request: CourseNameRequest) -> dict[str, Any]:
        try:
            course = app.state.runtime.rename_course(course_id, request.course_name)
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return _course_summary(course, include_topics=True)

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
        }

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
        history = _tutoring_history(app.state.runtime, request.tutoring_session_id)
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
) -> tuple[dict | None, str | None, dict | None]:
    """Generate, validate, and flag a CourseContext from syllabus text.

    Returns (cc, status, review).  Retries once on structural validation failure.
    Returns (None, 'generation_failed', None) or (None, 'validation_failed', None)
    on unrecoverable failure so callers can store the status without crashing.
    """
    if generator is None or not syllabus_text.strip():
        return None, None, None

    cc = status = review = None
    generation_failed = False
    for _attempt in range(2):
        try:
            cc = generator.generate(syllabus_text)
            generation_failed = False
        except (CourseContextGenerationError, Exception) as exc:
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
