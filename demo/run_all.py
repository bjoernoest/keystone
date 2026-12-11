"""End to end on one Plumbline store: change detected -> support scored -> plan gated.

    python demo/run_all.py            # temp store
    python demo/run_all.py --keep vendor.rl

1. Plumbline holds a vendor review: facts, beliefs, a decision, a task.
2. Keystone counts the independent lines behind each belief.
3. Foreman gates the plan: verify before act where support is weak.
4. A source changes. Plumbline flags it, Keystone re-scores, the gate re-routes.
"""
from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

from keystone.bridge import push, weak_support
from keystone.example import build_plumbline
from foreman.engine import PlanGovernor
from foreman.graph import PlanGraph
from foreman.support import apply_support_signals
from plumbline import Plumbline

BAR = "-" * 72


def say(title: str, *lines: str) -> None:
    print(f"\n{BAR}\n{title}\n{BAR}")
    for line in lines:
        print(line)


def plan_for(ids: dict) -> PlanGraph:
    """The agent's plan, with each assumption pointing at the Plumbline belief behind it."""
    g = PlanGraph()
    g.add_goal("goal", "Recommend Graphly, self-hosted")
    beliefs = {"a:fast": ("Graphly handles our 6-hop supplier queries", ids["fast"]),
               "a:host": ("The data must stay in our own EU cluster", ids["host"]),
               "a:ops": ("The team can run Kubernetes", ids["ops"])}
    for aid, (text, ref) in beliefs.items():
        g.add_assumption(aid, text, status="valid", uncertainty=0.3, memory_ref=ref)
    g.add_action("a:bench", "Benchmark Graphly on our data", cost=2.0)
    g.add_action("a:deploy", "Draft the self-hosted rollout plan", cost=3.0)
    g.requires("a:bench", "a:fast")
    g.requires("a:deploy", "a:host")
    g.requires("a:deploy", "a:ops")
    g.depends_on("a:deploy", "a:bench")
    for a in ("a:bench", "a:deploy"):
        g.implements(a, "goal")
    return g


def gate_line(gov: PlanGovernor) -> str:
    d = gov.decide("goal")
    detail = f" {d.assumption} via {d.check}" if d.route == "verify" else ""
    return f"gate -> {d.route.upper()}{detail}  ({d.reason})"


def show_signals(signals) -> None:
    for s in signals:
        print(f"  {s.severity:<11} {s.node:<5} {s.citations} citation(s) -> {s.lines} independent "
              f"line(s)   {s.text}")


def main(path: str, root: str) -> None:
    ids = build_plumbline(path, root)
    signals = weak_support(path)

    say("1. KEYSTONE: how well supported is each belief?",
        "Plumbline says all three beliefs are valid. Keystone counts independent lines:")
    show_signals(signals)

    plan = plan_for(ids)
    gov = PlanGovernor(plan)
    say("2. FOREMAN: should the agent act?",
        "Without Keystone: " + gate_line(gov))
    apply_support_signals(plan, [s.as_dict() for s in signals])
    print("With Keystone:    " + gate_line(gov))

    push(path, signals, block=True)
    sw = Plumbline(path, root=root)
    try:
        qs = sw.questions()
    finally:
        sw.close()
    say("3. PLUMBLINE: the weak beliefs become open questions that block work",
        *[f"  {q['id']}: {q['text'][:100]}" for q in qs])

    for check in [c["id"] for c in plan.nodes("Check") if c["id"].startswith("c:support:")]:
        gov.record_check(check, True, "found an independent source")
    say("4. The agent finds independent sources for the weak beliefs", gate_line(gov))

    Path(root, ids["changes"]).write_text("Counsel: EU-only hosting is now optional for non-personal data.")
    sw = Plumbline(path, root=root)
    try:
        flagged = sw.check()
    finally:
        sw.close()
    after = weak_support(path)
    say(f"5. {ids['changes']} changes. Plumbline flags {len(flagged.get('stale', []))} stale node(s)",
        "Keystone re-scores what is left:")
    show_signals([s for s in after if s.severity == "eroded"])
    apply_support_signals(plan, [s.as_dict() for s in after])
    print(gate_line(gov))
    gov.record_check("c:support:a:host", False, "no independent source for EU-only hosting")
    print("check failed -> " + gate_line(gov))

    print(f"\n{BAR}\nPlumbline saw the change. Keystone saw the support was thin. Foreman stopped the agent.\n{BAR}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", help="write the Plumbline store here instead of a temp dir")
    args = ap.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        main(args.keep or f"{tmp}/vendor-review.rl", tmp)
