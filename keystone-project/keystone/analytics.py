"""Graph analytics: blast radius, independent support, keystone nodes.

Every number is computed from graph structure. The LLM (in an adapter) may explain
it, but never produces it. Policies say which edges carry support, which merge
ancestry, and which nodes are independent roots.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any, Iterable

import networkx as nx

from .graph import EvidenceGraph, id_key

INF = 10 ** 6


@dataclass
class Policy:
    """How to interpret the graph for one analysis.

    ``support_edges`` point from the thing being supported to its evidence.
    ``ancestry_edges`` point from evidence to the data/method/root it derives from.
    """

    support_edges: tuple[str, ...] = ("SUPPORTED_BY", "USES", "CALLS", "DEPENDS_ON")
    dynamic_edges: tuple[str, ...] = ("UNKNOWN_CALL",)
    ancestry_edges: tuple[str, ...] = ("DERIVES_FROM", "USES", "DEPENDS_ON")
    root_kinds: tuple[str, ...] = ("Dataset", "Paper", "Method", "PackageVersion")
    target_kinds: tuple[str, ...] = ("Claim", "EntryPoint", "Test")
    min_confidence: float = 0.0
    observed_only: bool = False
    max_nodes: int = 5000  # analysis refuses larger subgraphs unless explicitly raised
    sensitivity: tuple["Policy", ...] = ()  # optional alternative policies for a range
    terminal_roots_only: bool = True  # a root with outgoing ancestry is not an independent root

    @property
    def rels(self) -> str:
        return "|".join(sorted(set(self.support_edges) | set(self.ancestry_edges) | set(self.dynamic_edges)))

    def edge_ok(self, props: dict) -> bool:
        if props.get("confidence", 1.0) < self.min_confidence:
            return False
        return not self.observed_only or bool(props.get("observed"))


@dataclass
class Path:
    nodes: list[str]
    confidence: float = 1.0
    observed: bool = True

    def as_dict(self) -> dict:
        return {"nodes": self.nodes, "confidence": round(self.confidence, 4), "observed": self.observed}


@dataclass
class BlastRadius:
    changed: str
    reachable: list[str]
    targets: list[str]
    paths: dict[str, Path]
    rerun_order: list[str]
    unknown_dynamic: bool = False
    must_targets: list[str] = field(default_factory=list)
    may_targets: list[str] = field(default_factory=list)
    unresolved: list[dict] = field(default_factory=list)
    mode: str = "may"

    def as_dict(self) -> dict:
        return {
            "changed": self.changed,
            "mode": self.mode,
            "reachable_count": len(self.reachable),
            "reachable": self.reachable,
            "targets": self.targets,
            "must_targets": self.must_targets,
            "may_targets": self.may_targets,
            "paths": {k: v.as_dict() for k, v in self.paths.items()},
            "rerun_order": self.rerun_order,
            "unresolved_dynamic": self.unresolved,
            "confidence": "observed" if self.mode == "must" else
                          ("static+observed" if not self.unknown_dynamic else "partial (dynamic calls may exist)"),
        }


@dataclass
class Independence:
    target: str
    lines: int
    paths: list[Path]
    roots: list[str]
    citation_count: int
    note: str = ""
    policy_info: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "target": self.target,
            "independent_lines": self.lines,
            "support_count": self.citation_count,
            "roots": self.roots,
            "paths": [p.as_dict() for p in self.paths],
            "note": self.note,
            "policy": self.policy_info,
        }


@dataclass
class KeystoneResult:
    node: str
    kind: str
    text: str
    targets_affected: int
    support_lost: int
    targets: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def _adj(graph: EvidenceGraph, policy: Policy) -> dict[str, list[tuple[str, dict]]]:
    return graph.adjacency(set(policy.support_edges) | set(policy.ancestry_edges) |
                           set(policy.dynamic_edges),
                           observed_only=policy.observed_only,
                           min_confidence=policy.min_confidence)


def shortest_path(graph: EvidenceGraph, start: str, end: str, policy: Policy,
                  reverse: bool = False) -> Path | None:
    adj = _adj(graph, policy)
    if reverse:
        rev: dict[str, list[tuple[str, dict]]] = {}
        for src, outs in adj.items():
            for dst, edge in outs:
                rev.setdefault(dst, []).append((src, edge))
        adj = rev
    prev: dict[str, tuple[str, dict] | None] = {start: None}
    q = deque([start])
    while q:
        cur = q.popleft()
        if cur == end:
            break
        for nxt, edge in adj.get(cur, []):
            if nxt not in prev:
                prev[nxt] = (cur, edge)
                q.append(nxt)
    if end not in prev:
        return None
    nodes, confidence, observed = [end], 1.0, True
    while nodes[-1] != start:
        parent, edge = prev[nodes[-1]]  # type: ignore[misc]
        nodes.append(parent)
        confidence *= edge.get("confidence", 1.0)
        observed = observed and bool(edge.get("observed", False))
    return Path(list(reversed(nodes)), confidence, observed)


def blast_radius(
    graph: EvidenceGraph,
    changed: str,
    target_kinds: Iterable[str] = ("EntryPoint", "Test"),
    policy: Policy | None = None,
    mode: str = "may",
) -> BlastRadius:
    """Everything downstream of ``changed`` and the targets it can reach.

    Direction matters: callers/dependents point at what they use, so a change to a
    dependency travels against the edges to its dependents.
    """
    if mode not in ("must", "may"):
        raise ValueError("mode must be 'must' or 'may'")
    policy = policy or Policy()
    effective = Policy(**{**policy.__dict__, "observed_only": mode == "must"})
    cache_key = ("blast", changed, tuple(target_kinds), mode, _policy_key(effective),
                 graph.analysis_fingerprint())
    cached = graph.cache(cache_key)
    if isinstance(cached, BlastRadius):
        return cached
    targets = set(target_kinds)
    # Relate performs the reachability traversal in Cypher; the Python index then
    # supplies witness paths and topological order. UNKNOWN_CALL points caller ->
    # unknown callee and is handled separately below.
    adj = graph.adjacency(set(effective.support_edges) | set(effective.ancestry_edges),
                          observed_only=effective.observed_only,
                          min_confidence=effective.min_confidence)
    dynamic_adj = graph.adjacency(effective.dynamic_edges, observed_only=False,
                                  min_confidence=effective.min_confidence)
    reverse_adj: dict[str, list[str]] = {}
    for src, outs in adj.items():
        for dst, _ in outs:
            reverse_adj.setdefault(dst, []).append(src)
    seen = {changed}
    frontier = [changed]
    while frontier:
        nxt: list[str] = []
        for cur in frontier:
            for parent in reverse_adj.get(cur, []):
                if parent not in seen:
                    seen.add(parent)
                    nxt.append(parent)
        frontier = sorted(set(nxt))
    kinds = {n["id"]: n["kind"] for n in graph.nodes()}
    reachable = sorted(seen - {changed}, key=id_key)
    targets_hit = sorted((n for n in reachable if kinds.get(n) in targets), key=id_key)
    paths = {}
    for t in targets_hit:
        p = shortest_path(graph, changed, t, effective, reverse=True)
        if p:
            paths[t] = p
    affected = set(reachable) | {changed}
    # Topological order over the affected subgraph (dependents after dependencies).
    indeg = {n: 0 for n in affected}
    users: dict[str, list[str]] = {n: [] for n in affected}
    for src, outs in adj.items():
        if src not in affected:
            continue
        for dst, _ in outs:
            if dst in affected:
                indeg[src] += 1
                users[dst].append(src)
    ready = sorted((n for n, d in indeg.items() if d == 0), key=id_key)
    topo: list[str] = []
    while ready:
        n = ready.pop(0)
        topo.append(n)
        for m in users[n]:
            indeg[m] -= 1
            if indeg[m] == 0:
                ready.append(m)
        ready.sort(key=id_key)
    # UNKNOWN_CALL points caller -> unresolved callee, so it does not participate
    # in dependency traversal. It still makes the result incomplete: report every
    # unresolved callee of a reachable node.
    unresolved = []
    for src, outs in dynamic_adj.items():
        if src not in seen:
            continue
        for dst, edge in outs:
            node = next((n for n in graph.nodes() if n["id"] == dst), None)
            unresolved.append({"node": dst, "kind": (node or {}).get("kind", "Unknown"),
                               "detail": (node or {}).get("name") or
                                         (node or {}).get("unresolved") or edge.get("evidence", dst)})
    static_only = [t for t in targets_hit if not paths.get(t) or not paths[t].observed]
    must_targets = [t for t in targets_hit if t in paths and paths[t].observed]
    may_targets = [t for t in static_only if t not in must_targets]
    unknown_dynamic = bool(unresolved) or bool(may_targets) or any(
        not e.get("observed", False) for e in graph.edges() if e["dst"] in seen)
    result = BlastRadius(changed, reachable, targets_hit, paths, topo,
                         unknown_dynamic=unknown_dynamic, must_targets=must_targets,
                         may_targets=may_targets, unresolved=unresolved, mode=mode)
    graph.cache_put(cache_key, result)
    return result


# ---------------------------------------------------------------------- independence
def _support_graph(graph: EvidenceGraph, target: str, policy: Policy,
                   exclude: str | None = None) -> tuple[nx.DiGraph, list[str], int]:
    """Directed graph target -> evidence -> ancestors, plus roots and direct support count."""
    support = set(policy.support_edges)
    ancestry = set(policy.ancestry_edges)
    roots = {n["id"] for n in graph.nodes() if n["kind"] in policy.root_kinds}
    if policy.terminal_roots_only:
        # A paper that cites a dataset is not itself an independent root; the dataset is.
        # A root with no outgoing ancestry/support edges is terminal and can root a line.
        has_outgoing = {e["src"] for e in graph.edges()
                        if e["rel"] in set(policy.support_edges) | set(policy.ancestry_edges)}
        roots -= has_outgoing
    G = nx.DiGraph()
    direct_support = 0
    adj = graph.adjacency(support | ancestry, policy.observed_only, policy.min_confidence)
    seen: set[str] = set()
    frontier = [target]
    while frontier:
        cur = frontier.pop()
        if cur in seen:
            continue
        seen.add(cur)
        for dst, edge in adj.get(cur, []):
            if dst == exclude:
                continue
            G.add_edge(cur, dst)
            if cur == target and edge["rel"] in support:
                direct_support += 1
            if dst not in seen:
                frontier.append(dst)
    roots = sorted(roots & set(G.nodes))
    return G, roots, direct_support


def _split_max_flow(G: nx.DiGraph, source: str, roots: list[str]) -> tuple[int, list[list[str]]]:
    """Node-disjoint paths from ``source`` to distinct ``roots`` (root capacity 1)."""
    H = nx.DiGraph()
    for n in G.nodes:
        # Roots can be intermediate nodes too, so only their terminal edge to the
        # sink has capacity one; their transit capacity stays unbounded.
        cap = INF if n == source or n in roots else 1
        H.add_edge(f"{n}__in", f"{n}__out", capacity=cap)
    for u, v in G.edges:
        H.add_edge(f"{u}__out", f"{v}__in", capacity=INF)
    for r in roots:
        H.add_edge(f"{r}__out", "__sink__", capacity=1)
    H.add_edge("__source__", f"{source}__in", capacity=INF)
    H.add_edge(f"{source}__in", f"{source}__out", capacity=INF)
    try:
        value, flow = nx.maximum_flow(
            H, "__source__", "__sink__", capacity="capacity",
            flow_func=nx.algorithms.flow.edmonds_karp)
    except nx.NetworkXError:
        return 0, []
    # decompose positive flow into source -> root paths
    paths: list[list[str]] = []
    remaining = {u: {v: f for v, f in vs.items() if f > 0} for u, vs in flow.items()}
    for _ in range(value):
        path = [source]
        cur = f"{source}__out"
        seen_steps = 0
        while cur != "__sink__" and seen_steps < 10_000:
            seen_steps += 1
            outs = remaining.get(cur, {})
            nxt = next((v for v, f in outs.items() if f > 0), None)
            if nxt is None:
                break
            outs[nxt] -= 1
            if nxt.endswith("__in"):
                original = nxt[:-4]
                if original != path[-1]:
                    path.append(original)
            cur = f"{nxt[:-4]}__out" if nxt.endswith("__in") else nxt
        if path[-1] in roots:
            paths.append(path)
    return int(value), paths


def _policy_info(policy: Policy) -> dict:
    return {
        "preset": getattr(policy, "preset_name", None),
        "version": getattr(policy, "preset_version", None),
        "support_edges": policy.support_edges,
        "ancestry_edges": policy.ancestry_edges,
        "root_kinds": policy.root_kinds,
        "observed_only": policy.observed_only,
        "min_confidence": policy.min_confidence,
        "terminal_roots_only": policy.terminal_roots_only,
        "disclaimer": "structural metric under the declared policy; not truth",
    }


def _policy_key(policy: Policy) -> tuple:
    return (policy.support_edges, policy.ancestry_edges, policy.root_kinds,
            policy.target_kinds, policy.min_confidence, policy.observed_only,
            policy.max_nodes, policy.sensitivity, policy.terminal_roots_only,
            policy.dynamic_edges)


def independent_support(
    graph: EvidenceGraph,
    target: str,
    policy: Policy | None = None,
    exclude: str | None = None,
) -> Independence:
    """Count node-disjoint support paths from ``target`` to distinct roots.

    A path is target -> evidence -> ancestor ... -> root. Roots have capacity one,
    so five citations that all converge on one dataset count as one line.
    """
    policy = policy or Policy()
    cache_key = ("independent", target, _policy_key(policy), exclude, graph.analysis_fingerprint())
    cached = graph.cache(cache_key)
    if isinstance(cached, Independence):
        return cached
    G, roots, direct = _support_graph(graph, target, policy, exclude)
    if not roots:
        result = Independence(target, 0, [], [], direct,
                              "no roots in the graph; add root kinds or ancestry edges",
                              _policy_info(policy))
        graph.cache_put(cache_key, result)
        return result
    if G.number_of_nodes() > policy.max_nodes:
        result = Independence(target, 0, [], sorted(roots), direct,
                              f"analysis skipped: support subgraph has {G.number_of_nodes()} nodes, "
                              f"over max_nodes={policy.max_nodes}; raise it explicitly or narrow the policy",
                              _policy_info(policy))
        graph.cache_put(cache_key, result)
        return result
    value, raw_paths = _split_max_flow(G, target, roots)
    paths = [Path(p) for p in raw_paths]
    result = Independence(target, value, paths, sorted(roots), direct, policy_info=_policy_info(policy))
    graph.cache_put(cache_key, result)
    return result


def keystones(
    graph: EvidenceGraph,
    targets: Iterable[str] | None = None,
    candidates: Iterable[str] | None = None,
    policy: Policy | None = None,
    limit: int = 10,
    max_candidates: int = 250,
) -> list[KeystoneResult]:
    """Rank nodes by how much independent support their removal would destroy.

    Exact for the candidates considered. ``max_candidates`` bounds the expensive
    simulation; candidates are ordered by structural reachability first so the
    cap keeps the most relevant ones. If a cap is applied, the result is marked.
    """
    policy = policy or Policy()
    all_nodes = graph.nodes()
    kinds = {n["id"]: n["kind"] for n in all_nodes}
    texts = {n["id"]: n.get("text") or n.get("name") or n["id"] for n in all_nodes}
    target_ids = list(targets) if targets is not None else [n["id"] for n in all_nodes
                                                           if n["kind"] in policy.target_kinds]
    target_key = tuple(target_ids)
    candidates = None if candidates is None else tuple(candidates)
    cache_key = ("keystones", target_key, candidates, _policy_key(policy),
                 graph.analysis_fingerprint(), max_candidates, limit)
    cached = graph.cache(cache_key)
    if isinstance(cached, list):
        return list(cached)
    if candidates is not None:
        candidate_ids = list(candidates)
    else:
        # Reachable ancestors first: nodes with no path to any target cannot matter.
        reachable: set[str] = set()
        for t in target_ids:
            reachable |= graph.python_upstream([t], policy.rels)
        candidate_ids = [n["id"] for n in all_nodes
                         if n["id"] not in set(target_ids) and n["id"] in reachable]
        candidate_ids.sort(key=lambda c: (-sum(1 for t in target_ids
                                               if c in graph.python_upstream([t], policy.rels)),
                                          id_key(c)))
    candidate_ids = candidate_ids[:max_candidates]
    baseline = {t: independent_support(graph, t, policy).lines for t in target_ids}
    results: list[KeystoneResult] = []
    for c in candidate_ids:
        affected, lost = [], 0
        for t in target_ids:
            after = independent_support(graph, t, policy, exclude=c).lines
            if after < baseline[t]:
                affected.append(t)
                lost += baseline[t] - after
        if affected:
            results.append(KeystoneResult(c, kinds.get(c, "Node"), texts.get(c, c),
                                          len(affected), lost, sorted(affected, key=id_key)))
    results.sort(key=lambda r: (-r.support_lost, -r.targets_affected, id_key(r.node)))
    results = results[:limit]
    graph.cache_put(cache_key, results)
    return list(results)


def blast_radius_dict(graph: EvidenceGraph, changed: str, **kw: Any) -> dict:
    return blast_radius(graph, changed, **kw).as_dict()
