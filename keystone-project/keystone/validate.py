"""Cross-check the two independent implementations of graph traversal/analytics.

Relate performs Cypher traversal; Python performs indexed traversal. They must
agree. This module is used by tests and by `keystone validate`, so the split is
verified rather than asserted in documentation.
"""
from __future__ import annotations

import random
from dataclasses import dataclass

from .graph import EvidenceGraph
from .analytics import Policy, blast_radius


@dataclass
class ValidationResult:
    ok: bool
    checks: int
    failures: list[str]

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def validate(graph: EvidenceGraph, policy: Policy | None = None,
             samples: int = 20, seed: int = 7) -> ValidationResult:
    """Compare Relate frontier traversal with Python adjacency traversal."""
    policy = policy or Policy()
    rng = random.Random(seed)
    nodes = [n["id"] for n in graph.nodes()]
    failures: list[str] = []
    checks = 0
    for node in rng.sample(nodes, min(samples, len(nodes))) if nodes else []:
        native = graph.native_downstream([node], policy.rels)
        python = graph.python_downstream([node], policy.rels)
        checks += 1
        if native != python:
            failures.append(f"downstream mismatch at {node}: native={len(native)} python={len(python)}")
    # blast-radius reachable sets must equal the native traversal
    for node in rng.sample(nodes, min(samples, len(nodes))) if nodes else []:
        br = blast_radius(graph, node, policy=policy)
        expected = graph.python_downstream([node], policy.rels)
        checks += 1
        if set(br.reachable) != expected:
            failures.append(f"blast radius mismatch at {node}: {len(br.reachable)} vs {len(expected)}")
    return ValidationResult(not failures, checks, failures)


def synthetic(n: int = 300, seed: int = 7) -> ValidationResult:
    """A synthetic DAG with a guaranteed long chain, for the validator itself."""
    rng = random.Random(seed)
    g = EvidenceGraph()
    for i in range(n):
        g.add_node(f"n{i}", "Function")
    for i in range(n - 1):
        g.add_edge(f"n{i+1}", "CALLS", f"n{i}")
        if i > 2 and rng.random() < 0.2:
            g.add_edge(f"n{i}", "CALLS", f"n{rng.randrange(i)}")
    return validate(g)
