from typing_extensions import TypedDict

from langgraph.graph import END, START, MessagesState, StateGraph


def build_chat_graph():
    g = StateGraph(MessagesState)
    g.add_node("echo", lambda s: {"messages": s["messages"][-1:]})
    g.add_edge(START, "echo")
    g.add_edge("echo", END)
    return g.compile()


class Flow(TypedDict):
    text: str


class Settings(TypedDict):
    tenant: str


def build_flow():
    g = StateGraph(Flow, context_schema=Settings)
    g.add_node("clean", lambda s: {"text": s["text"].strip()}, retry_policy=None)
    g.add_edge(START, "clean")
    g.add_edge("clean", END)
    return g.compile()
