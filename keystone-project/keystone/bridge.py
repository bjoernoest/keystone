"""Plumbline bridge: score the evidence behind a Plumbline store and feed weak spots back.

Plumbline knows *what changed*: sources are hashed and stale facts are flagged. Keystone knows
*how much independent support is left*. This module reads a Plumbline ``.rl`` file (never
writing to it while reading), rebuilds it as an evidence graph, and counts the independent
lines behind every assumption and decision. ``push`` then files a Plumbline Question for each
weak one, which Plumbline already knows how to surface and block on.
"""
from __future__ import annotations

from contextlib import closing, nullcontext
from dataclasses import dataclass, field
from typing import Any

from .analytics import Policy, independent_support
from .graph import EvidenceGraph
from .origins import UNKNOWN, assign_origins

NODE_LABELS = ("Source", "Fact", "Assumption", "Decision", "Task")
DEAD = ("stale", "contradicted", "superseded", "invalid")
SUPPORT = {"FROM": "SUPPORTED_BY", "DERIVED_FROM": "SUPPORTED_BY", "SUPPORTED_BY": "SUPPORTED_BY",
           "RESTS_ON": "SUPPORTED_BY", "IMPLEMENTS": "DEPENDS_ON", "DEPENDS_ON": "DEPENDS_ON",
           "CONTRADICTS": "CONTRADICTS"}
POLICY = Policy(support_edges=("SUPPORTED_BY",), ancestry_edges=("DERIVES_FROM",),
                root_kinds=("Source", "Origin"), target_kinds=("Assumption", "Decision"))
SEVERITY_ORDER = {"unsupported": 0, "eroded": 1, "echo": 2, "thin": 3}


def ingest_plumbline(path: str | Any, surviving: bool = False, into: EvidenceGraph | None = None) -> EvidenceGraph:
    """Rebuild a Plumbline store as an evidence graph.

    Sources that come from one place share an ``Origin`` and count as one line: five pages of one
    vendor's docs, or five sites carrying one press release (see ``keystone.origins``). With
    ``surviving`` set, evidence that Plumbline has marked stale, contradicted, superseded or invalid is
    left out, which answers "what support is left now".

    ``path`` is a store file, or the open store of a process that already holds it (``Plumbline.store``).
    """
    src = nullcontext(path) if hasattr(path, "q") else closing(EvidenceGraph(path, read_only=True))
    with src as opened:
        store = opened if hasattr(opened, "q") else opened.store
        rows = store.q("MATCH (n:R) RETURN n.id AS id, [l IN labels(n) WHERE l <> 'R'][0] AS label, "
                       "properties(n) AS p")
        edges = store.q("MATCH (a:R)-[r]->(b:R) RETURN a.id AS src, type(r) AS rel, b.id AS dst, "
                        "properties(r) AS props")
    out = into or EvidenceGraph()
    kept: dict[str, dict] = {}
    for r in rows:
        if r["label"] in NODE_LABELS:
            kept[r["id"]] = {"label": r["label"], **r["p"]}
    origin_of = assign_origins({i: n for i, n in kept.items() if n["label"] == "Source"})
    for origin in sorted(set(origin_of.values()), key=lambda o: o.id):
        if origin.id not in {n["id"] for n in out.nodes()}:
            out.add_node(origin.id, "Origin", text=origin.label, basis=origin.basis)
    for nid, n in kept.items():
        props = {"status": n.get("status", "valid"), "plumbline": n["label"]}
        if n["label"] == "Source":
            props["text"] = f"{n.get('kind', 'source')}: {n.get('ref', nid)}"
            props["skind"] = n.get("kind")
            if n.get("hash"):
                props["hash"] = n["hash"]
        else:
            props["text"] = n.get("text", nid)
            if n.get("confidence") is not None:
                props["confidence"] = n["confidence"]
        out.add_node(nid, n["label"], **props)
        if nid in origin_of:
            out.add_edge(nid, "DERIVES_FROM", origin_of[nid].id)
    for e in edges:
        rel = SUPPORT.get(e["rel"])
        if rel is None or e["src"] not in kept or e["dst"] not in kept:
            continue
        if surviving and rel != "DEPENDS_ON" and kept[e["dst"]].get("status") in DEAD:
            continue
        seen = (e.get("props") or {}).get("seen")  # set when the fact rests on a part of the source
        out.add_edge(e["src"], rel, e["dst"], **({"seen": seen} if seen else {}))
    return out


@dataclass
class Signal:
    node: str
    label: str
    text: str
    severity: str
    lines: int
    lines_declared: int
    citations: int
    roots: list[str]
    exposure: int
    dependents: list[str] = field(default_factory=list)
    blocks: list[str] = field(default_factory=list)
    unknown_origin: int = 0  # surviving sources whose origin could not be determined
    # What the belief was declared to rest on: source (or source#fact for a quoted part) -> content hash
    evidence: dict[str, str | None] = field(default_factory=dict)

    def message(self) -> str:
        why = {
            "unsupported": "has no surviving evidence",
            "eroded": f"lost evidence: {self.lines_declared} independent line(s) declared, {self.lines} left",
            "echo": f"{self.citations} citations but only {self.lines} independent line(s)",
            "thin": f"rests on only {self.lines} independent line(s) of evidence",
        }[self.severity]
        roots = f" Sources: {', '.join(self.roots)}." if self.roots else ""
        rides = f" {self.exposure} decision(s)/task(s) rest on it." if self.exposure else ""
        unknown = (f" The origin of {self.unknown_origin} source(s) is unknown, so they count as one line at most; "
                   "declare it if you know it." if self.unknown_origin else "")
        return (f"[keystone] {self.node} {why}.{roots}{unknown}{rides} "
                "Find a source independent of those roots, or verify it.")

    def as_dict(self) -> dict:
        return {"node": self.node, "kind": self.label, "text": self.text, "severity": self.severity,
                "independent_lines": self.lines, "independent_lines_declared": self.lines_declared,
                "citations": self.citations, "roots": self.roots, "exposure": self.exposure,
                "dependents": self.dependents, "blocks": self.blocks,
                "unknown_origin": self.unknown_origin, "evidence": self.evidence, "message": self.message()}


def weak_support(path: str | Any, min_lines: int = 2) -> list[Signal]:
    """Assumptions and decisions backed by fewer than ``min_lines`` surviving independent lines."""
    full, live = ingest_plumbline(path), ingest_plumbline(path, surviving=True)
    try:
        out: list[Signal] = []
        for n in live.nodes():
            if n["kind"] not in POLICY.target_kinds or n.get("status") in ("superseded", "contradicted"):
                continue
            now = independent_support(live, n["id"], POLICY)
            if now.lines >= min_lines:
                continue
            declared = independent_support(full, n["id"], POLICY).lines
            if now.lines == 0:
                sev = "unsupported"
            elif declared > now.lines:
                sev = "eroded"
            elif now.citation_count > now.lines:
                sev = "echo"
            else:
                sev = "thin"
            down = sorted(full.downstream([n["id"]], "SUPPORTED_BY|DEPENDS_ON"))
            by_id = {m["id"]: m for m in full.nodes()}
            declared_up = full.python_upstream([n["id"]], "SUPPORTED_BY")
            evidence = {(f"{e['dst']}#{e['src']}" if e.get("seen") else e["dst"]):
                        e.get("seen") or by_id[e["dst"]].get("hash")
                        for e in full.edges("SUPPORTED_BY")
                        if e["src"] in declared_up | {n["id"]} and by_id[e["dst"]]["kind"] == "Source"}
            live_up = live.python_upstream([n["id"]], "SUPPORTED_BY")
            unknown = sum(1 for e in live.edges("DERIVES_FROM")
                          if e["src"] in live_up and e["dst"] == f"origin:{UNKNOWN}")
            deps = [d for d in down if by_id[d]["kind"] in ("Decision", "Task")]
            tasks = [d for d in deps if by_id[d]["kind"] == "Task" and by_id[d].get("status") != "done"]
            out.append(Signal(n["id"], n["kind"], n.get("text", ""), sev, now.lines, declared,
                              now.citation_count, now.roots, len(deps), deps, tasks, unknown, evidence))
        out.sort(key=lambda s: (SEVERITY_ORDER[s.severity], -s.exposure, s.node))
        return out
    finally:
        full.close()
        live.close()


def push(path: str, signals: list[Signal], block: bool = False, agent: str = "keystone") -> list[str]:
    """File one open Plumbline Question per signal; returns the new question ids.

    Questions already open for a node are not repeated. With ``block``, the question also
    blocks the unfinished tasks that rest on the weak node, so nobody builds on it first.
    """
    from plumbline import Plumbline
    sw = Plumbline(path)
    try:
        have = {a for q in sw.questions() if q["text"].startswith("[keystone]") for a in q["about"]}
        made = []
        for s in signals:
            if s.node in have:
                continue
            made.append(sw.ask(s.message(), about=[s.node], blocks=s.blocks if block else [], agent=agent))
        return made
    finally:
        sw.close()
