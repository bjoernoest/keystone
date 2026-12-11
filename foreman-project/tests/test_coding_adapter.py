from demo.task import REPO, build
from foreman.adapters.coding import run_pytest
from foreman.engine import PlanGovernor


def test_real_pytest_suite_runs():
    ok, output = run_pytest(REPO)
    assert ok, output


def test_real_task_routes_and_blocks_on_failed_contract():
    g = build()
    gov = PlanGovernor(g)
    first = gov.decide("goal")
    assert first.route == "verify"
    assert first.assumption in ("idempotency", "all_calls_resolved")
    gov.record_check("contract", False, "ClientV3 rejects legacy-key-1")
    d = gov.decide("goal")
    assert d.route == "replan"
    assert set(d.blocked_actions) == {"implement", "tests", "docs"}
    assert gov.action_state("design") == "needs_verification"
