from app.agent import build_agent


def test_agent_builds():
    assert build_agent(None, []) is not None
