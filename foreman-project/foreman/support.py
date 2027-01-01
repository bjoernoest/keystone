"""Feed weak-support signals into the gate.

Keystone (or anything else) reports that a belief rests on thin or correlated evidence.
A plan assumption points at that belief with a ``memory_ref`` property. If the belief is
weak, the assumption goes back to ``untested`` and gets a check that asks for an
independent source, so the gate says ``verify`` before ``act``.

A passed check only covers the evidence it saw. The signal's state is stored with the assumption, and
if the evidence gets worse or its content changes afterwards, the assumption is reopened. Standing weak
support that a check has already accepted does not reopen it.

Signals are plain dicts (``node``, ``severity``, ``independent_lines``, ``message`` and, optionally,
``evidence``: source id -> content hash), so Foreman does not depend on Keystone.
"""
from __future__ import annotations

import json
from typing import Iterable

from .graph import PlanGraph

# Higher means less trusted; the assumption's uncertainty rises to at least this.
SEVERITY_UNCERTAINTY = {"unsupported": 0.95, "eroded": 0.85, "echo": 0.8, "thin": 0.6}
# How much support is left. ``echo`` and ``thin`` both mean one line, so neither is worse than the other.
_SUPPORT_LEFT = {"unsupported": 0, "eroded": 1, "echo": 2, "thin": 2}


def _state(sig: dict) -> dict:
    return {"severity": sig.get("severity", "thin"), "lines": sig.get("independent_lines"),
            "evidence": dict(sig.get("evidence") or {})}


def _got_worse(seen: dict, now: dict) -> bool:
    """Whether evidence was lost or changed since ``seen``. Added evidence is not a reason to reopen."""
    if _SUPPORT_LEFT.get(now["severity"], 2) < _SUPPORT_LEFT.get(seen["severity"], 2):
        return True
    if None not in (seen.get("lines"), now["lines"]) and now["lines"] < seen["lines"]:
        return True
    if not now["evidence"]:
        return False  # the signal does not say what it rests on
    return any(s not in now["evidence"] or (h is not None and now["evidence"][s] != h)
               for s, h in (seen.get("evidence") or {}).items())


def apply_support_signals(graph: PlanGraph, signals: Iterable[dict]) -> list[str]:
    """Weaken assumptions whose ``memory_ref`` has a weak-support signal. Returns the ids changed.

    ``signals`` is the complete current list: an assumption without one has recovered, and its next
    signal counts as new.
    """
    by_ref = {s["node"]: s for s in signals}
    changed = []
    for node in graph.nodes("Assumption"):
        aid, status = node["id"], node.get("status")
        sig = by_ref.get(node.get("memory_ref"))
        if sig is None:
            if status == "valid" and node.get("weak_support"):
                graph.store.q("MATCH (n:R {id: $id}) SET n.weak_support = null, n.weak_reason = null, "
                              "n.weak_state = null", id=aid)
                graph._invalidate()
            continue
        found = graph.evidence_for(aid)
        if status in ("refuted", "superseded") or (
                status != "valid" and any(e["rel"] == "REFUTES" for e in found)):
            continue  # known to be wrong, which is stronger than weakly supported
        state = _state(sig)
        if status == "valid" and node.get("weak_support"):
            seen = json.loads(node["weak_state"]) if node.get("weak_state") else {
                "severity": node["weak_support"], "lines": None, "evidence": {}}
            if not _got_worse(seen, state):
                if seen != state:  # better, or more sources: later losses are measured from here
                    graph.store.q("MATCH (n:R {id: $id}) SET n.weak_support = $sev, n.weak_reason = $why, "
                                  "n.weak_state = $state", id=aid, sev=state["severity"],
                                  why=sig.get("message", ""), state=json.dumps(state, sort_keys=True))
                    graph._invalidate()
                continue
        # Earlier check results were about other evidence. Keep them as history, but do not let them
        # decide the status any more.
        for e in found:
            graph.unlink(e["evidence"]["id"], e["rel"], aid)
            graph.link(e["evidence"]["id"], f"PREVIOUSLY_{e['rel']}", aid)
        uncertainty = max(float(node.get("uncertainty", 0.5)),
                          SEVERITY_UNCERTAINTY.get(sig.get("severity"), 0.6))
        graph.store.q("MATCH (n:R {id: $id}) SET n.status = 'untested', n.uncertainty = $u, "
                      "n.weak_support = $sev, n.weak_reason = $why, n.weak_state = $state",
                      id=aid, u=uncertainty, sev=state["severity"],
                      why=sig.get("message", ""), state=json.dumps(state, sort_keys=True))
        check_id = f"c:support:{aid}"
        if not graph.checks_for(aid):  # keep a real check if the plan already has one
            graph.add_check(check_id, f"Find a source independent of the current ones for: {node['text']}",
                            cost=1.0, resolves=[aid])
        graph._invalidate()
        changed.append(aid)
    return changed
