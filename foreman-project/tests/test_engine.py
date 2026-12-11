import pytest

from foreman.engine import PlanGovernor, Policy
from foreman.fixtures import payment_migration
from foreman.graph import PlanGraph


def test_gate_verifies_before_acting_and_prevents_waste():
    g = payment_migration()
    gov = PlanGovernor(g)
    first = gov.decide("goal")
    assert first.route == "verify"
    assert first.assumption == "a:idempotency"
    assert first.check == "c:idempotency"
    assert first.risk > 0


def test_refutation_blocks_downstream_actions_and_replans():
    g = payment_migration()
    gov = PlanGovernor(g)
    gov.record_check("c:idempotency", False, "v3 rejects the key format")
    d = gov.decide("goal")
    assert d.route == "replan"
    assert set(d.blocked_actions) == {"a:implement", "a:tests", "a:docs"}
    assert gov.action_state("a:design") == "needs_verification"
    assert gov.action_state("a:implement") == "blocked"


def test_valid_checks_unlock_actions_in_order():
    g = payment_migration()
    gov = PlanGovernor(g)
    assert gov.decide("goal").route == "verify"
    gov.record_check("c:idempotency", True)
    assert gov.decide("goal").assumption == "a:calls"
    gov.record_check("c:calls", True)
    d = gov.decide("goal")
    assert d.route == "act" and d.action == "a:design"
    assert gov.complete_action("a:design")["status"] == "done"
    assert gov.decide("goal").action == "a:implement"


def test_no_gate_runs_everything_and_reports_waste():
    from foreman.demo import no_gate
    result = no_gate(say=lambda _: None)
    assert all(s["status"] == "done" for s in result["steps"])
    assert result["wasted"] == ["a:implement", "a:tests", "a:docs"]


def test_full_demo_is_deterministic():
    from foreman.demo import run
    a = run(say=lambda _: None)
    b = run(say=lambda _: None)
    assert a == b
    assert a["with_gate"]["replan"]["route"] == "replan"
    assert a["with_gate"]["final"]["route"] == "act"


def test_coverage_and_risk_are_graph_derived():
    g = payment_migration()
    gov = PlanGovernor(g)
    assert gov.coverage("goal") == pytest.approx(1 / 3)
    assert gov.risk("goal") > 0
    gov.record_check("c:idempotency", True)
    gov.record_check("c:calls", True)
    assert gov.coverage("goal") == 1.0
    assert gov.risk("goal") == 0.0


def test_custom_policy_can_skip_untested_assumptions():
    g = payment_migration()
    gov = PlanGovernor(g, Policy(verify_untested=False))
    assert gov.decide("goal").route == "act"


def test_unverified_check_does_not_pass():
    g = payment_migration()
    gov = PlanGovernor(g)
    gov.record_check("c:idempotency", False)
    assert gov.assumption_status("a:idempotency") == "refuted"
    assert gov.assumption_status("a:retry") == "valid"


def test_action_dependencies_block_until_done():
    g = PlanGraph()
    g.add_goal("goal", "g")
    g.add_action("a1", "one")
    g.add_action("a2", "two")
    g.depends_on("a2", "a1")
    g.implements("a1", "goal")
    g.implements("a2", "goal")
    gov = PlanGovernor(g)
    assert gov.action_state("a2") == "waiting"
    assert gov.complete_action("a2")["refused"] == "waiting"
    assert gov.complete_action("a1")["status"] == "done"
    assert gov.action_state("a2") == "ready"


def test_replan_replaces_refuted_assumption_and_reruns_sequence():
    from foreman.demo import with_gate
    result = with_gate(say=lambda _: None)
    assert result["first"]["route"] == "verify"
    assert result["replan"]["route"] == "replan"
    assert result["final"]["route"] == "act"
    assert result["final"]["action"] in ("a:adapter", "a:design")
