from langchain.agents import AgentState, create_agent


class RiskState(AgentState):
    supplier: str


def build_agent(model, tools):
    return create_agent(model, tools, state_schema=RiskState, system_prompt="You are a supplier-risk analyst.")
