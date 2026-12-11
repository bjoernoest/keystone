"""Agent-facing gate.

The gate is the product. It turns the current plan graph into one routing decision:
act, verify, replan, stop, or done. It can be used directly or as a LangGraph node.
"""
from __future__ import annotations

from typing import Callable

from .engine import Decision, PlanGovernor, Policy


def decide(governor: PlanGovernor, goal: str | None = None) -> Decision:
    return governor.decide(goal)


def make_langgraph_gate(governor: PlanGovernor, goal: str | None = None,
                        goal_key: str = "goal") -> Callable[[dict], dict]:
    """Return a LangGraph node that routes to act/verify/replan/stop/done.

    The node puts a ``foreman`` dict on the state and sets ``route`` to the
    decision route. Wire conditional edges from that route.
    """

    def node(state: dict) -> dict:
        g = goal or state.get(goal_key)
        decision = governor.decide(g)
        return {**state, "foreman": decision.as_dict(), "route": decision.route}

    return node


def make_langgraph_router(governor: PlanGovernor, mapping: dict[str, str] | None = None) -> Callable[[dict], str]:
    """Map Foreman routes to graph edges.

    ``mapping`` defaults to identity names; pass e.g. {"act": "execute",
    "verify": "verify", "replan": "plan", "stop": "end", "done": "end"}.
    """

    def route(state: dict) -> str:
        route = state.get("foreman", {}).get("route", "stop")
        return (mapping or {}).get(route, route)

    return route
