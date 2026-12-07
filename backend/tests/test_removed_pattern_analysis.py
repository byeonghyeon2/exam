"""Prevent the retired analysis API from being exposed again accidentally."""

from app.main import app


def test_pattern_analysis_routes_are_removed_but_explanations_and_wrong_notes_remain() -> None:
    paths = app.openapi()["paths"]
    assert not any("ai-concept-summary" in path for path in paths)
    assert "/api/v1/wrong-notes" in paths
    assert "/api/v1/study/history" in paths
    assert "/api/v1/questions/{question_id}/explanation/generate" in paths
