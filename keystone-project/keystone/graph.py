"""Keystone: an evidence-structure graph.

The store holds typed nodes and typed edges. It deliberately knows nothing about
claims, packages, datasets or tests: those are adapters. Analysis policies decide
which edges carry support, which edges merge ancestry, and which nodes count as
independent roots.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Iterable

from .store import Store

DEP_DEFAULT = "SUPPORTS|DERIVES_FROM|USES|CALLS|DEPENDS_ON"


class KeystoneError(ValueError):
    """Raised for invalid graph operations."""


def id_key(node_id: str) -> tuple[str, int]:
    prefix, _, num = node_id.rpartition("-")
    return (prefix, int(num)) if num.isdigit() else (node_id, -1)


class EvidenceGraph:
    def __init__(
        self,
        path: str = ":memory:",
        root: str | Path | None = None,
        clock=time.time,
        read_only: bool = False,
    ):
        self.store = Store(path, read_only=read_only)
        self.clock = clock
        self.root = Path(root).resolve() if root else Path.cwd()
        self._version = 0
        self._nodes_cache: dict[str, dict] | None = None
        self._edges_cache: list[dict] | None = None
        self._adj_cache: dict[tuple, list[tuple[str, dict]]] | None = None
        self._analysis_cache: dict[tuple, object] = {}
        if not read_only:
            self.store.q("MERGE (m:Meta {id: 'meta'}) ON CREATE SET m.seq = 0, m.schema = 1")

    def close(self) -> None:
        self.store.close()

    # ------------------------------------------------------------------ basics
    def add_node(self, node_id: str | None = None, kind: str = "Node", **props: Any) -> str:
        kind = _identifier(kind)
        node_id = node_id or self.store.next_id(kind.lower())
        body = {**props, "id": node_id, "created_at": self.clock()}
        self.store.q(f"CREATE (n:R:{kind}) SET n = $p", p=body)
        self._invalidate()
        return node_id

    def add_edge(
        self,
        src: str,
        rel: str,
        dst: str,
        confidence: float = 1.0,
        evidence: str | None = None,
        observed: bool = False,
        **props: Any,
    ) -> None:
        """Add a typed edge.

        ``observed`` means runtime-observed (vs statically inferred). Edges can be
        added again with stronger evidence; the merged edge is observed if either
        version was observed and keeps the highest confidence.
        """
        if src == dst:
            raise KeystoneError(f"{src} cannot depend on itself")
        rel = _identifier(rel)
        if not 0 <= confidence <= 1:
            raise KeystoneError("confidence must be between 0 and 1")
        body = {**props, "confidence": float(confidence), "observed": bool(observed)}
        if evidence:
            body["evidence"] = evidence
        rows = self.store.q(
            f"MATCH (a:R {{id: $a}}), (b:R {{id: $b}}) MERGE (a)-[r:{rel}]->(b) "
            "SET r += $p, r.observed = coalesce(r.observed, false) OR $observed, "
            "r.confidence = CASE WHEN coalesce(r.confidence, 0) > $confidence "
            "THEN r.confidence ELSE $confidence END RETURN count(r) AS c",
            a=src, b=dst, p=body, observed=bool(observed), confidence=float(confidence),
        )
        if not rows or rows[0]["c"] != 1:
            raise KeystoneError(f"cannot link {src} -[{rel}]-> {dst}")
        self._invalidate()

    def get(self, node_id: str) -> dict:
        rows = self.store.q(
            "MATCH (n:R {id: $id}) RETURN [l IN labels(n) WHERE l <> 'R'][0] AS kind, properties(n) AS p",
            id=node_id,
        )
        if not rows:
            raise KeystoneError(f"unknown id: {node_id}")
        return {"kind": rows[0]["kind"], **rows[0]["p"]}

    def _invalidate(self) -> None:
        self._version += 1
        self._nodes_cache = None
        self._edges_cache = None
        self._adj_cache = None
        self._analysis_cache = {}

    def nodes(self, kind: str | None = None) -> list[dict]:
        if self._nodes_cache is None:
            rows = self.store.q(
                "MATCH (n:R) RETURN n.id AS id, [l IN labels(n) WHERE l <> 'R'][0] AS kind, "
                "properties(n) AS p")
            self._nodes_cache = {r["id"]: {"id": r["id"], "kind": r["kind"], **r["p"]} for r in rows}
        if kind:
            return [n for n in self._nodes_cache.values() if n["kind"] == kind]
        return list(self._nodes_cache.values())

    def edges(self, rel: str | None = None) -> list[dict]:
        if self._edges_cache is None:
            stmt = "MATCH (a:R)-[r]->(b:R) RETURN a.id AS src, type(r) AS rel, b.id AS dst, properties(r) AS props"
            self._edges_cache = []
            for r in self.store.q(stmt):
                props = r.pop("props")
                self._edges_cache.append({**r, **props})
        if rel:
            return [e for e in self._edges_cache if e["rel"] == rel]
        return list(self._edges_cache)

    def adjacency(self, rels: Iterable[str], observed_only: bool = False,
                  min_confidence: float = 0.0) -> dict[str, list[tuple[str, dict]]]:
        """Indexed outgoing adjacency for the requested relation types.

        The full graph is loaded once per mutation version, not once per traversal.
        """
        key = ("|".join(sorted(set(rels))), observed_only, min_confidence)
        if self._adj_cache is None:
            self._adj_cache = {}
        if key not in self._adj_cache:
            wanted = set(rels)
            out: dict[str, list[tuple[str, dict]]] = {}
            for e in self.edges():
                if e["rel"] not in wanted:
                    continue
                if e.get("confidence", 1.0) < min_confidence:
                    continue
                if observed_only and not e.get("observed"):
                    continue
                out.setdefault(e["src"], []).append((e["dst"], e))
            self._adj_cache[key] = out
        return self._adj_cache[key]

    def version(self) -> int:
        return self._version

    # ------------------------------------------------------------------ traversal
    def upstream(self, ids: Iterable[str], rels: str = DEP_DEFAULT) -> tuple[set[str], list[tuple[str, str, str]]]:
        """Everything ``ids`` depends on, plus the edges used."""
        seen = set(ids)
        frontier = sorted(seen)
        edges: list[tuple[str, str, str]] = []
        while frontier:
            rows = self.store.q(
                f"UNWIND $ids AS i MATCH (x:R {{id: i}})-[r:{rels}]->(u) "
                "RETURN x.id AS x, type(r) AS t, u.id AS u", ids=frontier)
            edges.extend((r["x"], r["t"], r["u"]) for r in rows)
            frontier = sorted({r["u"] for r in rows} - seen)
            seen.update(frontier)
        return seen, sorted(set(edges))

    def downstream(self, ids: Iterable[str], rels: str = DEP_DEFAULT) -> set[str]:
        """Everything that transitively depends on ``ids``."""
        seen = set(ids)
        frontier = sorted(seen)
        while frontier:
            rows = self.store.q(
                f"UNWIND $ids AS i MATCH (x:R {{id: i}})<-[r:{rels}]-(n) RETURN DISTINCT n.id AS id",
                ids=frontier)
            frontier = sorted({r["id"] for r in rows} - seen)
            seen.update(frontier)
        return seen - set(ids)

    def python_upstream(self, ids: Iterable[str], rels: str = DEP_DEFAULT) -> set[str]:
        """Everything ``ids`` depends on (follow edges forward)."""
        start = set(ids)
        seen = set(start)
        frontier = sorted(start)
        adj = self.adjacency(rels.split("|"))
        while frontier:
            nxt: list[str] = []
            for cur in frontier:
                for dst, _ in adj.get(cur, []):
                    if dst not in seen:
                        seen.add(dst)
                        nxt.append(dst)
            frontier = sorted(set(nxt))
        return seen - start

    def python_downstream(self, ids: Iterable[str], rels: str = DEP_DEFAULT) -> set[str]:
        """Everything that depends on ``ids`` (reverse of the edge direction)."""
        start = set(ids)
        seen = set(start)
        frontier = sorted(start)
        adj = self.adjacency(rels.split("|"))
        reverse: dict[str, list[str]] = {}
        for src, outs in adj.items():
            for dst, _ in outs:
                reverse.setdefault(dst, []).append(src)
        while frontier:
            nxt: list[str] = []
            for cur in frontier:
                for parent in reverse.get(cur, []):
                    if parent not in seen:
                        seen.add(parent)
                        nxt.append(parent)
            frontier = sorted(set(nxt))
        return seen - start

    def native_downstream(self, ids: Iterable[str], rels: str) -> set[str]:
        """Relate-native traversal for dependents, using one Cypher query per frontier.

        Relate caps variable-length patterns at 64 hops, so this walks the graph in
        Cypher frontiers instead. It is still Relate doing the traversal (one indexed
        query per depth), and it is correct at any depth. The Python adjacency
        traversal is cross-checked against it in tests.
        """
        start = set(ids)
        seen = set(start)
        frontier = sorted(start)
        while frontier:
            rows = self.store.q(
                f"UNWIND $ids AS i MATCH (x:R {{id: i}})<-[:{rels}]-(n) "
                "RETURN DISTINCT n.id AS id", ids=frontier)
            frontier = sorted({r["id"] for r in rows} - seen)
            seen.update(frontier)
        return seen - start

    def subgraph(self, node_ids: Iterable[str], rels: str = DEP_DEFAULT) -> dict:
        ids = set(node_ids)
        nodes = self.store.q(
            "UNWIND $ids AS i MATCH (n:R {id: i}) "
            "RETURN n.id AS id, [l IN labels(n) WHERE l <> 'R'][0] AS kind, properties(n) AS p",
            ids=sorted(ids))
        edges = self.store.q(
            f"UNWIND $ids AS i MATCH (a:R {{id: i}})-[r:{rels}]->(b:R) WHERE b.id IN $ids "
            "RETURN a.id AS src, type(r) AS rel, b.id AS dst, properties(r) AS props", ids=sorted(ids))
        return {
            "nodes": [{"id": r["id"], "kind": r["kind"], **r["p"]} for r in nodes],
            "edges": [{**{k: v for k, v in r.items() if k != "props"}, **r["props"]} for r in edges],
        }

    # ------------------------------------------------------------------ convenience
    @staticmethod
    def from_dict(spec: dict, path: str = ":memory:") -> "EvidenceGraph":
        g = EvidenceGraph(path)
        for n in spec.get("nodes", []):
            g.add_node(**n)
        for e in spec.get("edges", []):
            g.add_edge(**e)
        return g

    def export(self) -> dict:
        return self.store.export()

    def fingerprint(self) -> str:
        return self.store.fingerprint()

    def snapshot_key(self) -> tuple[int, str]:
        """A cache-safe key: mutation version plus persisted fingerprint."""
        return (self._version, self.fingerprint())

    def cache(self, key: tuple) -> object | None:
        return self._analysis_cache.get(key)

    def cache_put(self, key: tuple, value: object) -> None:
        self._analysis_cache[key] = value

    def analysis_fingerprint(self) -> str:
        """Cheap fingerprint over the in-memory graph, for analysis cache keys."""
        import hashlib
        import json
        blob = json.dumps({"n": sorted(self.nodes(), key=lambda n: n["id"]),
                           "e": sorted(self.edges(), key=lambda e: (e["src"], e["rel"], e["dst"]))},
                          sort_keys=True, default=str)
        return hashlib.sha256(blob.encode()).hexdigest()


def _identifier(name: str) -> str:
    if not name.replace("_", "").isalnum():
        raise KeystoneError(f"invalid identifier: {name!r}")
    return name
