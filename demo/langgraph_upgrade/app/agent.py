from langgraph.graph import StateGraph
from langgraph.prebuilt import create_react_agent


def build_agent(model, tools):
    return create_react_agent(model, tools, prompt="You are a supplier-risk analyst.")


def build_workflow(state, config):
    return StateGraph(state, config_schema=config)
