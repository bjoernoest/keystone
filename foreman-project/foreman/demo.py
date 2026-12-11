"""Deterministic demo: the same plan with and without the gate.

Without the gate, the agent executes in topological order and builds on the
idempotency assumption before checking it. The migration fails at integration.

With Foreman, the gate first demands the idempotency contract check. It fails,
the graph marks the assumption refuted, and the plan is blocked before the
implementation is touched. The agent can then replan.
"""
from __future__ import annotations

from .engine import PlanGovernor
from .fixtures import payment_migration


def no_gate(say=print) -> dict:
    g = payment_migration()
    gov = PlanGovernor(g, policy=__import__("foreman.engine", fromlist=["Policy"]).Policy(
        verify_untested=False))
    order = []
    for action in ("a:design", "a:implement", "a:tests", "a:docs"):
        result = gov.complete_action(action)
        order.append(result)
    say("WITHOUT GATE: the agent executes every step in order.")
    for r in order:
        say(f"  {r['id']}: {r['status']}")
    say("  Integration: the v3 client rejects a valid idempotency key -> rollback.")
    say("  Work built on the false assumption: a:implement, a:tests, a:docs.")
    return {"mode": "no_gate", "steps": order, "wasted": ["a:implement", "a:tests", "a:docs"]}


def with_gate(say=print) -> dict:
    g = payment_migration()
    gov = PlanGovernor(g)
    say("WITH GATE: the agent asks the graph what to do next.")
    first = gov.decide("goal")
    say(f"  {first.route}: {first.reason} (risk {first.risk})")
    assert first.route == "verify" and first.assumption == "a:idempotency"
    gov.record_check("c:idempotency", False, "v3 rejects the existing idempotency key format")
    second = gov.decide("goal")
    say(f"  evidence recorded: idempotency assumption REFUTED")
    say(f"  {second.route}: {second.reason}")
    say(f"  blocked actions: {', '.join(second.blocked_actions)}")
    assert second.route == "replan"
    assert set(second.blocked_actions) == {"a:implement", "a:tests", "a:docs"}
    say("  Re-plan: introduce a key-translation adapter and a new idempotency check.")
    g.add_assumption("a:translated", "the adapter translates legacy keys to v3 format",
                     load_bearing=True, uncertainty=0.4, cost=1.0)
    g.add_action("a:adapter", "Implement key-translation adapter", cost=2.0)
    g.add_action("a:contract", "Run translated-key contract test", cost=1.0)
    g.add_check("c:translated", "Verify translated key against v3 sandbox", cost=1.0,
                resolves=["a:translated"])
    g.requires("a:adapter", "a:translated")
    g.depends_on("a:contract", "a:adapter")
    g.depends_on("a:tests", "a:contract")
    g.implements("a:adapter", "goal")
    g.implements("a:contract", "goal")
    g.set_status("a:idempotency", "superseded")
    # The original assumption no longer blocks the goal: the new path does.
    for e in g.edges("BLOCKS"):
        if e["dst"] == "goal" and e["src"] == "a:idempotency":
            g.unlink(e["src"], "BLOCKS", e["dst"])
    third = gov.decide("goal")
    say(f"  {third.route}: verify {third.assumption} before implementing")
    assert third.route == "verify" and third.assumption == "a:calls"
    gov.record_check("c:calls", True, "all dynamic call sites resolved")
    gov.record_check("c:translated", True, "translated keys accepted")
    fourth = gov.decide("goal")
    say(f"  {fourth.route}: {fourth.reason}")
    say(f"  coverage={fourth.coverage:.2f} risk={fourth.risk}")
    assert fourth.route == "act" and fourth.action == "a:adapter"
    return {"mode": "gate", "first": first.as_dict(), "replan": second.as_dict(),
            "final": fourth.as_dict(), "avoided": ["a:implement", "a:tests", "a:docs"]}


def run(say=print) -> dict:
    say("PLANGAPH: agents should not act on unchecked assumptions.")
    say("")
    a = no_gate(say)
    say("")
    b = with_gate(say)
    say("")
    say("All checks passed. The gate changed the order and prevented the wasted work.")
    return {"no_gate": a, "with_gate": b}


if __name__ == "__main__":
    run()
