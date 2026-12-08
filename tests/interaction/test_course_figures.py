"""Visual aids are part of the course-scoped tutoring conversation."""
from types import SimpleNamespace

from fastapi.testclient import TestClient

from digital_professor.course_context.ingestion import DocumentIngestionService, SourceUpload
from digital_professor.runtime import DemoApplication, TimestampedTraceStore
from digital_professor.tutoring.course_figures import build_course_figure
from digital_professor.webapp.app import create_app


def test_course_table_is_an_inline_tutor_turn(tmp_path):
    runtime = DemoApplication(trace_store=TimestampedTraceStore(tmp_path))
    work = DocumentIngestionService().ingest_course([
        SourceUpload("syllabus.txt", "text/plain", b"110.108 Calculus I\nSpring 2026\nCourse overview: rate of change."),
        SourceUpload("lecture_notes.md", "text/markdown", b"Lecture notes: displacement\nMeasured displacement over time in the experiment:\n| Time (s) | Displacement (m) |\n|---|---|\n|0|2|\n|1|5|\n|2|8|"),
    ])
    runtime.publish_course(work)
    with TestClient(create_app(runtime=runtime)) as api:
        text = "Show me a plot of displacement over time from lecture."
        init = api.post("/api/sessions", json={"course_id":work.course_id, "question":text})
        url = "/api/sessions/" + init.json()["session_id"]
        response = api.post(url + "/turns", json={"text":text}).json()
        assert response["figure"]["points"] == [[0,2],[1,5],[2,8]]
        assert "lecture_notes.md" in response["message"]
        assert response["sources"][0]["filename"] == "lecture_notes.md"
        transcript = api.get(url).json()["transcript"]
        assert transcript[-1]["figure"] == response["figure"]
        assert "Displacement (m)" in runtime.sessions[init.json()["session_id"]].engine.history[-1]["content"]
        follow = api.post(url + "/turns", json={"text":"Displacement increases by 3 m every second."})
        assert follow.status_code == 200 and "figure" not in follow.json()
        assert api.get("/api/tools/figure-practice").status_code == 404


def test_unrelated_or_unsubstantiated_figure_is_omitted():
    note = SimpleNamespace(passage=SimpleNamespace(document_type="lecture_notes", text="Time,Volume\n0,10\n1,15"))
    assert build_course_figure("Plot the residuals", "regression", [note]) is None
    assert build_course_figure("Plot Volume=x*y", "Volume", [note]) is None


def test_tutor_computes_the_requested_function_and_interval(tmp_path):
    runtime = DemoApplication(trace_store=TimestampedTraceStore(tmp_path))
    course = DocumentIngestionService().ingest_course([
        SourceUpload("syllabus.txt", "text/plain", b"110.108 Calculus I\nSpring 2026"),
        SourceUpload("lecture_notes.md", "text/markdown", b"Quadratics and their rates of change."),
    ])
    runtime.publish_course(course)
    request = "Can you plot y=2x^2-1 from -2 to 2?"
    session = runtime.start_session(course_id=course.course_id, question=request)
    turn = runtime.run_turn(session.session_id, request)
    figure = turn["figure"]
    assert figure["points"][0] == [-2,7] and figure["points"][-1] == [2,7]
    assert all(abs(y-(2*x*x-1)) < 1e-10 for x,y in figure["points"])
    assert not turn["sources"] and "from your input" in turn["message"]
    assert runtime.session_snapshot(session.session_id)["transcript"][-1]["figure"] == figure


def test_student_points_and_non_plottable_prompts():
    from digital_professor.plotting import from_text

    figure = from_text("plot (0, 1), (2, 3), (4, 8)", command=True)
    assert figure.points == [(0,1),(2,3),(4,8)]
    assert from_text("plot my residuals", command=True) is None
    assert from_text("plot y=1/x from -1 to 1", command=True).kind == "scatter"
