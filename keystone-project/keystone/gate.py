"""Verification gate for agent answers.

The gate is the product: an observer records where an answer came from, then the
gate computes structural support and returns a verdict. An agent may ignore a
tool; a gate in its control flow cannot be skipped.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from . import EvidenceGraph, Policy, independent_support, keystones

VERDICTS = ("ok", "weak", "echo", "contested", "unverified")


@dataclass
class Verdict:
    status: str
    claim: str
    support_count: int = 0
    independent_lines: int = 0
    keystones: list[dict] = field(default_factory=list)
    reason: str = ""
    sources: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return self.__dict__.copy()

    @property
    def passes(self) -> bool:
        return self.status == "ok"


class Observer:
    """Record agent runs, tool outputs and draft claims in the evidence graph."""

    def __init__(self, graph: EvidenceGraph, agent: str = "agent"):
        self.graph = graph
        self.agent = agent

    def record_run(self, run_id: str, name: str, tool: str | None = None, **props: Any) -> str:
        return self.graph.add_node(run_id, "Run", name=name, agent=self.agent,
                                   tool=tool or name, **props)

    def record_source(self, source_id: str, ref: str, kind: str = "Source", **props: Any) -> str:
        return self.graph.add_node(source_id, kind, ref=ref, **props)

    def record_claim(self, claim_id: str, text: str, source_ids: Iterable[str] = (),
                     derived_from: Iterable[str] = (), **props: Any) -> str:
        self.graph.add_node(claim_id, "Claim", text=text, agent=self.agent, **props)
        for s in source_ids:
            self.graph.add_edge(claim_id, "SUPPORTED_BY", s, observed=True)
        for d in derived_from:
            self.graph.add_edge(claim_id, "DERIVES_FROM", d, observed=True)
        return claim_id


def verify(
    graph: EvidenceGraph,
    claim: str,
    policy: Policy | None = None,
    min_independent: int = 2,
    claim_text: str | None = None,
) -> Verdict:
    """Assess one claim's structural support.

    ``weak``: too little support. ``echo``: several supports share one root.
    ``contested``: a CONTRADICTS edge points at the claim. ``unverified``: the
    graph has no usable roots. ``ok``: enough independent support.
    """
    policy = policy or Policy()
    contradicted = [e for e in graph.edges("CONTRADICTS") if e["dst"] == claim]
    if contradicted:
        return Verdict("contested", claim, reason=f"contradicted by {len(contradicted)} source(s)",
                       sources=[e["src"] for e in contradicted])
    ind = independent_support(graph, claim, policy)
    ks = [k.as_dict() for k in keystones(graph, targets=[claim], policy=policy, limit=3)]
    if policy.sensitivity:
        from .policies import sensitivity_range
        ind_range = sensitivity_range(graph, claim, [policy, *policy.sensitivity])
    else:
        ind_range = None
    sources = [e["dst"] for e in graph.edges() if e["src"] == claim and e["rel"] in policy.support_edges]
    if ind.note.startswith("analysis skipped"):
        return Verdict("unverified", claim, support_count=ind.citation_count, independent_lines=0,
                       keystones=ks, reason=ind.note, sources=sources)
    if ind_range is not None:
        ind.note = f"{ind.note} sensitivity {ind_range['min']}..{ind_range['max']} across policies"
    if ind.lines == 0:
        return Verdict("unverified", claim, support_count=ind.citation_count, independent_lines=0,
                       keystones=ks, reason=ind.note or "no independent roots", sources=sources)
    if ind.citation_count >= 2 and ind.lines == 1:
        return Verdict("echo", claim, support_count=ind.citation_count, independent_lines=1,
                       keystones=ks,
                       reason=f"{ind.citation_count} supports collapse to one independent root "
                              f"({ind.roots[0] if ind.roots else 'unknown'})", sources=sources)
    if ind.lines < min_independent:
        return Verdict("weak", claim, support_count=ind.citation_count, independent_lines=ind.lines,
                       keystones=ks, reason=f"only {ind.lines} independent line(s)", sources=sources)
    return Verdict("ok", claim, support_count=ind.citation_count, independent_lines=ind.lines,
                   keystones=ks, reason="enough independent support", sources=sources)


def gate(
    graph: EvidenceGraph,
    claims: dict[str, str],
    policy: Policy | None = None,
    min_independent: int = 2,
) -> dict:
    """Verify several claims and return a routing verdict for an agent graph.

    ``route`` is "answer" when every claim passes, otherwise "research".
    """
    verdicts = {cid: verify(graph, cid, policy, min_independent, text) for cid, text in claims.items()}
    bad = {cid: v for cid, v in verdicts.items() if not v.passes}
    return {
        "route": "answer" if not bad else "research",
        "verdicts": {cid: v.as_dict() for cid, v in verdicts.items()},
        "failed": sorted(bad),
        "reason": "; ".join(f"{cid}: {v.reason}" for cid, v in bad.items()) or "all claims pass",
    }


def make_langgraph_gate(graph: EvidenceGraph, claims_key: str = "claims", policy: Policy | None = None,
                        min_independent: int = 2) -> Callable[[dict], dict]:
    """Return a LangGraph node that routes to ``answer`` or ``research``."""

    def node(state: dict) -> dict:
        claims = state.get(claims_key) or {}
        result = gate(graph, claims, policy, min_independent)
        return {**state, "keystone": result, "route": result["route"]}

    return node
