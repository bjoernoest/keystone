"""Feed weak-support signals into the gate.

Keystone (or anything else) reports that a belief rests on thin or correlated evidence.
A plan assumption points at that belief with a ``memory_ref`` property. If the belief is
weak, the assumption goes back to ``untested`` and gets a check that asks for an
independent source, so the gate says ``verify`` before ``act``.

Signals are plain dicts (``node``, ``severity``, ``independent_lines``, ``message``), so
Foreman does not depend on Keystone.
"""
from __future__ import annotations

from typing import Iterable

from .graph import PlanGraph

# Higher means less trusted; the assumption's uncertainty rises to at least this.
SEVERITY_UNCERTAINTY = {"unsupported": 0.95, "eroded": 0.85, "echo": 0.8, "thin": 0.6}


def apply_support_signals(graph: PlanGraph, signals: Iterable[dict]) -> list[str]:
    """Weaken assumptions whose ``memory_ref`` has a weak-support signal. Returns the ids changed."""
    by_ref = {s["node"]: s for s in signals}
    changed = []
    for node in graph.nodes("Assumption"):
        sig = by_ref.get(node.get("memory_ref"))
        if sig is None:
            continue
        if node.get("status") == "valid" and node.get("weak_support"):
            continue  # already weakened, then verified by a check
        aid = node["id"]
        uncertainty = max(float(node.get("uncertainty", 0.5)),
                          SEVERITY_UNCERTAINTY.get(sig.get("severity"), 0.6))
        graph.store.q("MATCH (n:R {id: $id}) SET n.status = 'untested', n.uncertainty = $u, "
                      "n.weak_support = $sev, n.weak_reason = $why",
                      id=aid, u=uncertainty, sev=sig.get("severity", "thin"),
                      why=sig.get("message", ""))
        check_id = f"c:support:{aid}"
        if not graph.checks_for(aid):  # keep a real check if the plan already has one
            graph.add_check(check_id, f"Find a source independent of the current ones for: {node['text']}",
                            cost=1.0, resolves=[aid])
        graph._invalidate()
        changed.append(aid)
    return changed
