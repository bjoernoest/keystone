from langchain_core.language_models.fake_chat_models import GenericFakeChatModel

from app.agent import build_agent


def test_agent_builds():
    assert build_agent(GenericFakeChatModel(messages=iter([])), []) is not None
