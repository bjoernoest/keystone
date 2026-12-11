from foreman.engine import PlanGovernor
from foreman.graph import PlanGraph
from foreman.support import apply_support_signals


def _plan():
    g = PlanGraph()
    g.add_goal("goal", "Ship")
    g.add_assumption("a:fast", "Graphly is fast", status="valid", memory_ref="a-7")
    g.add_action("a:build", "Build it")
    g.requires("a:build", "a:fast")
    g.implements("a:build", "goal")
    return g


SIGNAL = {"node": "a-7", "severity": "echo", "independent_lines": 1, "message": "3 citations, 1 line"}


def test_valid_assumption_is_acted_on_without_signal():
    assert PlanGovernor(_plan()).decide("goal").route == "act"


def test_weak_support_sends_gate_to_verify_then_act():
    g = _plan()
    assert apply_support_signals(g, [SIGNAL]) == ["a:fast"]
    gov = PlanGovernor(g)
    d = gov.decide("goal")
    assert (d.route, d.assumption, d.check) == ("verify", "a:fast", "c:support:a:fast")
    gov.record_check("c:support:a:fast", True, "found an independent source")
    assert apply_support_signals(g, [SIGNAL]) == []
    assert gov.decide("goal").route == "act"


def test_unrelated_signal_is_ignored():
    g = _plan()
    assert apply_support_signals(g, [{**SIGNAL, "node": "a-99"}]) == []
