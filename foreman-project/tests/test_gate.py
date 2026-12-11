from foreman.engine import PlanGovernor
from foreman.fixtures import payment_migration
from foreman.gate import make_langgraph_gate, make_langgraph_router


def test_langgraph_gate_routes_verify_then_act():
    g = payment_migration()
    gov = PlanGovernor(g)
    node = make_langgraph_gate(gov, "goal")
    state = node({"goal": "goal"})
    assert state["route"] == "verify"
    assert state["foreman"]["check"] == "c:idempotency"

    gov.record_check("c:idempotency", True)
    gov.record_check("c:calls", True)
    state = node({"goal": "goal"})
    assert state["route"] == "act"
    assert state["foreman"]["action"] == "a:design"


def test_router_maps_custom_edges():
    g = payment_migration()
    gov = PlanGovernor(g)
    router = make_langgraph_router(gov, {"verify": "check", "act": "execute", "replan": "plan"})
    node = make_langgraph_gate(gov, "goal")
    state = node({"goal": "goal"})
    assert router(state) == "check"
