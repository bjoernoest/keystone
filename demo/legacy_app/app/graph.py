from typing_extensions import TypedDict

from langgraph.graph import END, MessageGraph, StateGraph


def build_chat_graph():
    g = MessageGraph()
    g.add_node("echo", lambda messages: messages[-1])
    g.set_entry_point("echo")
    g.add_edge("echo", END)
    return g.compile()


class Flow(TypedDict):
    text: str


class Settings(TypedDict):
    tenant: str


def build_flow():
    g = StateGraph(Flow, config_schema=Settings)
    g.add_node("clean", lambda s: {"text": s["text"].strip()}, retry=None)
    g.set_entry_point("clean")
    g.add_edge("clean", END)
    return g.compile()
