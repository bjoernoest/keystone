from langgraph.prebuilt import create_react_agent
from langgraph.prebuilt.chat_agent_executor import AgentState


class RiskState(AgentState):
    supplier: str


def build_agent(model, tools):
    return create_react_agent(model, tools, state_schema=RiskState, state_modifier="You are a supplier-risk analyst.")
