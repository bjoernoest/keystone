"""Foreman: a graph-native plan governor.

The engine does not invent plans. An agent (or adapter) supplies a goal, a set of
plan steps, the assumptions each step rests on, and checks that can validate those
assumptions. The graph then decides whether to act, verify, replan, or stop.

Core node types:
- Goal: what should be achieved.
- Assumption: something the plan relies on.
- Action: a step that can be executed.
- Check: an executable/observable test of an assumption.
- Evidence: an observation produced by a check or an external source.
- Outcome: the result of an action.

Core edges (dependent -> what it rests on):
- REQUIRES: action -> assumption, action -> action
- VALIDATED_BY: assumption -> check
- SUPPORTS / REFUTES: evidence -> assumption
- PREVIOUSLY_SUPPORTS / PREVIOUSLY_REFUTES: evidence -> assumption, from before the evidence changed
- PRODUCED_BY: evidence -> check
- IMPLEMENTS: action -> goal
- RESULT_OF: outcome -> action
- BLOCKS: assumption -> goal (optional explicit blocker)
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Iterable

from .store import Store


class PlanError(ValueError):
    """Raised for invalid plan graph operations."""


def id_key(node_id: str) -> tuple[str, int]:
    prefix, _, num = node_id.rpartition("-")
    return (prefix, int(num)) if num.isdigit() else (node_id, -1)


class PlanGraph:
    def __init__(self, path: str = ":memory:", clock=time.time, read_only: bool = False):
        self.store = Store(path, read_only=read_only)
        self.clock = clock
        self._version = 0
        self._cache: dict[tuple, Any] = {}
        self._nodes: dict[str, dict] | None = None
        self._edges: list[dict] | None = None
        if not read_only:
            self.store.q("MERGE (m:Meta {id: 'meta'}) ON CREATE SET m.seq = 0, m.schema = 1")

    def close(self) -> None:
        self.store.close()

    # ------------------------------------------------------------------ write
    def add_goal(self, goal_id: str, text: str, **props: Any) -> str:
        return self._add(goal_id, "Goal", text=text, **props)

    def add_assumption(self, assumption_id: str, text: str, load_bearing: bool = True,
                       uncertainty: float = 0.5, cost: float = 1.0, **props: Any) -> str:
        return self._add(assumption_id, "Assumption", text=text, load_bearing=bool(load_bearing),
                         uncertainty=float(uncertainty), cost=float(cost),
                         status=props.pop("status", "untested"), **props)

    def add_action(self, action_id: str, text: str, cost: float = 1.0, **props: Any) -> str:
        return self._add(action_id, "Action", text=text, cost=float(cost),
                         status=props.pop("status", "pending"), **props)

    def add_check(self, check_id: str, text: str, cost: float = 1.0,
                  resolves: Iterable[str] = (), **props: Any) -> str:
        self._add(check_id, "Check", text=text, cost=float(cost), **props)
        for assumption in resolves:
            self.link(assumption, "VALIDATED_BY", check_id)
        return check_id

    def add_evidence(self, evidence_id: str, text: str, check_id: str | None = None,
                     supports: Iterable[str] = (), refutes: Iterable[str] = (),
                     confidence: float = 1.0, **props: Any) -> str:
        self._add(evidence_id, "Evidence", text=text, confidence=float(confidence), **props)
        if check_id:
            self.link(evidence_id, "PRODUCED_BY", check_id)
        for a in supports:
            self.link(evidence_id, "SUPPORTS", a)
        for a in refutes:
            self.link(evidence_id, "REFUTES", a)
        return evidence_id

    def add_outcome(self, outcome_id: str, action_id: str, text: str, **props: Any) -> str:
        self._add(outcome_id, "Outcome", text=text, **props)
        self.link(outcome_id, "RESULT_OF", action_id)
        return outcome_id

    def _add(self, node_id: str, kind: str, **props: Any) -> str:
        body = {**props, "id": node_id, "created_at": self.clock()}
        self.store.q(f"CREATE (n:R:{kind}) SET n = $p", p=body)
        self._invalidate()
        return node_id

    def link(self, src: str, rel: str, dst: str, **props: Any) -> None:
        if src == dst:
            raise PlanError(f"{src} cannot link to itself")
        rows = self.store.q(
            f"MATCH (a:R {{id: $a}}), (b:R {{id: $b}}) MERGE (a)-[r:{rel}]->(b) SET r += $p "
            "RETURN count(r) AS c", a=src, b=dst, p=props)
        if not rows or rows[0]["c"] != 1:
            raise PlanError(f"cannot link {src} -[{rel}]-> {dst}")
        self._invalidate()

    def requires(self, action: str, assumption: str) -> None:
        self.link(action, "REQUIRES", assumption)

    def depends_on(self, action: str, other: str) -> None:
        self.link(action, "REQUIRES", other)

    def implements(self, action: str, goal: str) -> None:
        self.link(action, "IMPLEMENTS", goal)

    def blocks(self, assumption: str, goal: str) -> None:
        self.link(assumption, "BLOCKS", goal)

    def unlink(self, src: str, rel: str, dst: str) -> None:
        self.store.q(f"MATCH (a:R {{id: $a}})-[r:{rel}]->(b:R {{id: $b}}) DELETE r", a=src, b=dst)
        self._invalidate()

    def set_status(self, node_id: str, status: str) -> None:
        self.store.q("MATCH (n:R {id: $id}) SET n.status = $s", id=node_id, s=status)
        self._invalidate()

    # ------------------------------------------------------------------ read
    def _invalidate(self) -> None:
        self._version += 1
        self._cache = {}
        self._nodes = None
        self._edges = None

    def nodes(self, kind: str | None = None) -> list[dict]:
        if self._nodes is None:
            rows = self.store.q(
                "MATCH (n:R) RETURN n.id AS id, [l IN labels(n) WHERE l <> 'R'][0] AS kind, "
                "properties(n) AS p")
            self._nodes = {r["id"]: {"id": r["id"], "kind": r["kind"], **r["p"]} for r in rows}
        values = list(self._nodes.values())
        return [n for n in values if n["kind"] == kind] if kind else values

    def get(self, node_id: str) -> dict:
        for n in self.nodes():
            if n["id"] == node_id:
                return n
        raise PlanError(f"unknown id: {node_id}")

    def edges(self, rel: str | None = None) -> list[dict]:
        if self._edges is None:
            rows = self.store.q(
                "MATCH (a:R)-[r]->(b:R) RETURN a.id AS src, type(r) AS rel, b.id AS dst, properties(r) AS props")
            self._edges = []
            for r in rows:
                props = r.pop("props")
                self._edges.append({**r, **props})
        return [e for e in self._edges if e["rel"] == rel] if rel else list(self._edges)

    def upstream(self, node_id: str, rels: tuple[str, ...] = ("REQUIRES",)) -> set[str]:
        adj: dict[str, list[str]] = {}
        for e in self.edges():
            if e["rel"] in rels:
                adj.setdefault(e["src"], []).append(e["dst"])
        seen, frontier = set(), [node_id]
        while frontier:
            cur = frontier.pop()
            for nxt in adj.get(cur, []):
                if nxt not in seen:
                    seen.add(nxt)
                    frontier.append(nxt)
        return seen

    def downstream(self, node_id: str, rels: tuple[str, ...] = ("REQUIRES",)) -> set[str]:
        reverse: dict[str, list[str]] = {}
        for e in self.edges():
            if e["rel"] in rels:
                reverse.setdefault(e["dst"], []).append(e["src"])
        seen, frontier = set(), [node_id]
        while frontier:
            cur = frontier.pop()
            for prev in reverse.get(cur, []):
                if prev not in seen:
                    seen.add(prev)
                    frontier.append(prev)
        return seen

    def assumptions_of(self, action_id: str) -> set[str]:
        return {n for n in self.upstream(action_id, ("REQUIRES",)) if self.get(n)["kind"] == "Assumption"}

    def actions_for(self, goal_id: str) -> set[str]:
        return {n for n in self.downstream(goal_id, ("IMPLEMENTS",)) if self.get(n)["kind"] == "Action"}

    def checks_for(self, assumption_id: str) -> list[dict]:
        return [self.get(e["dst"]) for e in self.edges()
                if e["src"] == assumption_id and e["rel"] == "VALIDATED_BY"]

    def evidence_for(self, assumption_id: str) -> list[dict]:
        out = []
        for e in self.edges():
            if e["dst"] == assumption_id and e["rel"] in ("SUPPORTS", "REFUTES"):
                out.append({"rel": e["rel"], "edge": e, "evidence": self.get(e["src"])})
        return out

    def export(self) -> dict:
        return self.store.export()

    def fingerprint(self) -> str:
        return self.store.fingerprint()
