from app.tools import run_tool


def test_tool_runs():
    assert run_tool("add", {"a": 1, "b": 2}) == 3
