from types import SimpleNamespace

from digital_professor.retrieval.index import CourseRetrievalIndex


def test_course_graph_respects_sources_and_boosts_direct_then_prerequisite():
    def passage(pid, concept, kind="lecture_notes"):
        return SimpleNamespace(passage_id=pid, concept_ids=(concept,), text="velocity",
                               document_type=kind, document_id=pid, page_number=2, line_start=1, line_end=3)

    workspace = SimpleNamespace(course_id="physics", course_context={"Concept": [
        {"id": "acceleration", "prerequisite_ids": ["speed"]}]}, documents=[
            SimpleNamespace(chunks=[passage("a", "motion"), passage("b", "speed"),
                                    passage("c", "acceleration"), passage("d", "acceleration", "syllabus")])])
    index = CourseRetrievalIndex(workspace)
    hits = index.search("velocity", concept_ids=("acceleration",), document_types={"lecture_notes"})
    assert [hit.passage.passage_id for hit in hits] == ["c", "b", "a"]
    assert hits[0].highlight_url.endswith("?page=2&line_start=1&line_end=3")
    assert not index.search("unrelated", concept_ids=("acceleration",))
