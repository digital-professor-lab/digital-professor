from __future__ import annotations

import pytest

from digital_professor.course_context.generator import (
    CourseContextGenerationError,
    _normalize_module_result,
)


def test_module_result_ids_are_bound_to_the_outline_module() -> None:
    module = {"id": "esl.10-support-vector-machines"}
    result = {
        "Concept": [
            {
                "id": "esl.10-support-vm.linear-separator",
                "module_id": "esl.10-support-vm",
                "prerequisite_ids": [],
            },
            {
                "id": "esl.10-support-vm.maximal-margin-classifier",
                "module_id": "esl.10-support-vm",
                "prerequisite_ids": ["esl.10-support-vm.linear-separator"],
            },
        ],
        "assumptions": [
            {"entity": "Module", "id": "esl.10-support-vm"},
            {
                "entity": "Concept",
                "id": "esl.10-support-vm.maximal-margin-classifier",
            },
        ],
    }

    normalized = _normalize_module_result(result, module)

    assert [concept["id"] for concept in normalized["Concept"]] == [
        "esl.10-support-vector-machines.linear-separator",
        "esl.10-support-vector-machines.maximal-margin-classifier",
    ]
    assert all(
        concept["module_id"] == module["id"] for concept in normalized["Concept"]
    )
    assert normalized["Concept"][1]["prerequisite_ids"] == [
        "esl.10-support-vector-machines.linear-separator"
    ]
    assert normalized["assumptions"][0]["id"] == module["id"]
    assert normalized["assumptions"][1]["id"] == normalized["Concept"][1]["id"]


def test_module_result_without_concepts_is_rejected() -> None:
    with pytest.raises(CourseContextGenerationError, match="did not produce any concepts"):
        _normalize_module_result({"Concept": []}, {"id": "course.module"})
