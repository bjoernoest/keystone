from app.graph import build_chat_graph, build_flow


def test_graphs_build():
    assert build_chat_graph() is not None
    assert build_flow().invoke({"text": " hi "}) == {"text": "hi"}
