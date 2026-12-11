"""Adapter contract: map an external source into the generic evidence graph.

An adapter MUST:
- produce stable ids (same input -> same ids);
- record evidence on every edge;
- mark observed vs statically inferred edges;
- never silently resolve an unknown call as a concrete one;
- expose a manifest with name/version/input/parser version.

An adapter MUST NOT decide what "independent" means. That is a Policy.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Protocol

from ..graph import EvidenceGraph


@dataclass
class AdapterManifest:
    name: str
    version: str
    input: str
    parser_version: str
    edge_types: tuple[str, ...] = ()
    node_kinds: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return self.__dict__.copy()


class Adapter(Protocol):
    manifest: AdapterManifest

    def load(self, source: Any, graph: EvidenceGraph) -> None: ...


def validate_graph(graph: EvidenceGraph, manifest: AdapterManifest) -> list[str]:
    """Check adapter conformance. Returns a list of problems (empty means clean)."""
    problems = []
    if not manifest.name or not manifest.version:
        problems.append("manifest needs name and version")
    node_ids = {n["id"] for n in graph.nodes()}
    kinds = {n["kind"] for n in graph.nodes()}
    for e in graph.edges():
        if e["src"] not in node_ids or e["dst"] not in node_ids:
            problems.append(f"dangling edge {e['src']} -[{e['rel']}]-> {e['dst']}")
        if "evidence" not in e:
            problems.append(f"edge without evidence: {e['src']} -[{e['rel']}]-> {e['dst']}")
        if manifest.edge_types and e["rel"] not in manifest.edge_types:
            problems.append(f"undeclared edge type {e['rel']}")
    for kind in kinds:
        if manifest.node_kinds and kind not in manifest.node_kinds:
            problems.append(f"undeclared node kind {kind}")
    return problems


def conform(manifest: AdapterManifest, required_edges: Iterable[str] = ()) -> callable:
    """Decorator that attaches a manifest to an adapter function."""

    def wrap(fn):
        fn.manifest = manifest
        fn.required_edges = tuple(required_edges)
        return fn

    return wrap
