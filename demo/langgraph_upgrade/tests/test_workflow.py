from app.agent import build_workflow


def test_workflow_builds():
    assert build_workflow(dict, dict) is not None
