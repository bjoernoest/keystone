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


def _verified(sig):
    """A plan whose weak belief has just passed its check."""
    g = _plan()
    apply_support_signals(g, [sig])
    gov = PlanGovernor(g)
    gov.record_check("c:support:a:fast", True, "ok")
    assert gov.decide("goal").route == "act"
    return g, gov


def test_evidence_lost_after_the_check_reopens_the_belief():
    g, gov = _verified({**SIGNAL, "evidence": {"src-1": "h1"}})
    lost = {**SIGNAL, "severity": "unsupported", "independent_lines": 0, "evidence": {"src-1": "h1"}}
    assert apply_support_signals(g, [lost]) == ["a:fast"]
    assert gov.decide("goal").route == "verify"                      # the old pass no longer counts
    gov.record_check("c:support:a:fast", True, "ok again")
    assert apply_support_signals(g, [lost]) == []
    assert gov.decide("goal").route == "act"


def test_changed_source_reopens_but_added_source_does_not():
    g, gov = _verified({**SIGNAL, "evidence": {"src-1": "h1", "src-2": None}})
    assert apply_support_signals(g, [{**SIGNAL, "evidence": {"src-1": "h1", "src-2": "h2", "src-3": "h3"}}]) == []
    assert apply_support_signals(g, [{**SIGNAL, "evidence": {"src-1": "h1", "src-2": "h2", "src-3": "new"}}]) == ["a:fast"]
    assert gov.decide("goal").route == "verify"


def test_recovery_moves_the_baseline():
    none = {**SIGNAL, "severity": "unsupported", "independent_lines": 0}
    g, _ = _verified(none)
    assert apply_support_signals(g, [{**SIGNAL, "severity": "thin"}]) == []
    assert apply_support_signals(g, [none]) == ["a:fast"]
    g, _ = _verified(none)
    assert apply_support_signals(g, []) == []                        # fully recovered
    assert apply_support_signals(g, [none]) == ["a:fast"]


def test_weak_signal_does_not_revive_a_refuted_belief():
    g = _plan()
    apply_support_signals(g, [SIGNAL])
    gov = PlanGovernor(g)
    gov.record_check("c:support:a:fast", False, "it is slow")
    assert apply_support_signals(g, [SIGNAL]) == []
    assert gov.decide("goal").route == "replan"


def test_old_failure_does_not_decide_a_reopened_belief():
    g = _plan()
    apply_support_signals(g, [SIGNAL])
    gov = PlanGovernor(g)
    gov.record_check("c:support:a:fast", False, "broken")
    gov.record_check("c:support:a:fast", True, "fixed")
    assert apply_support_signals(g, [{**SIGNAL, "severity": "unsupported", "independent_lines": 0}]) == ["a:fast"]
    assert gov.decide("goal").route == "verify"
