"""Plumbline engine: memory layer, coordination layer and propagation.

Every public method runs in one ``Store.tx()`` (process lock + one Relate
transaction), so concurrent callers in the server process are serialised.
Propagation is deterministic: no LLM, no wall clock except the injected one.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Iterable

from . import anchors, guard
from . import sources as src
from .sources import SourceSpec
from .store import Store

DEP = "DERIVED_FROM|SUPPORTED_BY|RESTS_ON|IMPLEMENTS|DEPENDS_ON"
DEP_TYPES = set(DEP.split("|"))
PREFIX = {"Source": "src", "Fact": "f", "Assumption": "a", "Decision": "d", "Task": "t", "Change": "ch",
          "Question": "q", "Handoff": "h"}
BELIEF = ("Fact", "Assumption")
DEFAULT_LEASE = 300.0
ACTIONS = ("redo_task", "verify", "do_task")


class PlumblineError(ValueError):
    """Raised for invalid requests (unknown id, wrong node kind, refused claim...)."""


def id_key(node_id: str) -> tuple[str, int]:
    prefix, _, num = node_id.rpartition("-")
    return (prefix, int(num)) if num.isdigit() else (node_id, -1)


def _health(label: str, props: dict) -> str:
    status = props.get("status")
    if label in BELIEF:
        return {"contradicted": "broken", "stale": "risk"}.get(status, "ok")
    if label == "Decision":
        return {"invalid": "broken", "at_risk": "risk"}.get(status, "ok")
    if label == "Task":
        return "risk" if props.get("at_risk") else "ok"
    return "ok"


_RANK = {"ok": 0, "risk": 1, "broken": 2}

# Optional properties that recall() and why() show only when they are set.
_OPTIONAL = ("by", "confidence", "verified_by", "verified_at", "type", "rationale", "alternatives")


def _confidence(value: float | None) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
        raise PlumblineError("confidence must be a number from 0 to 1")
    return float(value)


class Plumbline:
    def __init__(
        self,
        path: str = ":memory:",
        root: str | Path | None = None,
        clock: Callable[[], float] = time.time,
        read_only: bool = False,
    ):
        """Open (or create) a store.

        ``root`` is the directory relative file sources resolve against. A file store
        remembers its root relative to its own location, so a committed store finds its
        sources on any clone; an explicit ``root`` overrides it for this session.
        """
        self.store = Store(path, read_only=read_only)
        self.clock = clock
        self._exposure_cache: dict[str, tuple[int, int]] = {}
        store_dir = Path(path).resolve().parent if path != ":memory:" else None
        rows = self.store.q("MATCH (m:Meta {id: 'meta'}) RETURN m.root AS r")
        saved = rows[0]["r"] if rows else None
        if root:
            self.root = Path(root).resolve()
        elif saved is not None and store_dir:
            self.root = (store_dir / saved).resolve()
        else:
            self.root = Path.cwd()
        if store_dir and saved is None and not read_only:
            self.store.q("MATCH (m:Meta {id: 'meta'}) SET m.root = $r",
                         r=os.path.relpath(self.root, store_dir))

    def close(self) -> None:
        self.store.close()

    # convenience constructors for sources (mirrors the plan's Python API)
    file = staticmethod(src.file)
    url = staticmethod(src.url)
    user = staticmethod(src.user)

    # ======================================================================
    # graph helpers
    # ======================================================================
    def _q(self, stmt: str, **params: Any) -> list[dict]:
        return self.store.q(stmt, **params)

    def get(self, node_id: str) -> dict:
        rows = self._q(
            "MATCH (n:R {id: $id}) RETURN [l IN labels(n) WHERE l <> 'R'][0] AS label, properties(n) AS p",
            id=node_id,
        )
        if not rows:
            raise PlumblineError(f"unknown id: {node_id}")
        return {"label": rows[0]["label"], **rows[0]["p"]}

    def _expect(self, node_id: str, *labels: str) -> dict:
        node = self.get(node_id)
        if node["label"] not in labels:
            raise PlumblineError(f"{node_id} is a {node['label']}, expected {' or '.join(labels)}")
        return node

    def _create(self, label: str, props: dict) -> str:
        node_id = props.get("id") or self.store.next_id(PREFIX[label])
        self._q(f"CREATE (n:R:{label}) SET n = $p", p={**props, "id": node_id, "created_at": self.clock()})
        return node_id

    def _link(self, a: str, rel: str, b: str, props: dict | None = None) -> None:
        if a == b:
            raise PlumblineError(f"{a} cannot depend on itself")
        rows = self._q(
            f"MATCH (x:R {{id: $a}}), (y:R {{id: $b}}) MERGE (x)-[r:{rel}]->(y) SET r += $p RETURN count(r) AS c",
            a=a, b=b, p=props or {},
        )
        if not rows or rows[0]["c"] != 1:
            raise PlumblineError(f"cannot link {a} -[{rel}]-> {b}")
        if rel in DEP_TYPES:
            self._bump_structure()

    def _bump_structure(self) -> None:
        """Dependency edges changed: cached exposures are out of date."""
        self._q("MATCH (m:Meta {id: 'meta'}) SET m.structure = coalesce(m.structure, 0) + 1")

    def _exposure(self, node_id: str) -> int:
        """Number of distinct transitive dependents, cached until the dependency structure changes."""
        version = self._q("MATCH (m:Meta {id: 'meta'}) RETURN coalesce(m.structure, 0) AS v")[0]["v"]
        hit = self._exposure_cache.get(node_id)
        if hit and hit[0] == version:
            return hit[1]
        n = len(self.dependents([node_id]))
        self._exposure_cache[node_id] = (version, n)
        return n

    def _set(self, node_id: str, field: str, to: Any, event: str, cause: str | None = None,
             extra: dict | None = None) -> bool:
        """Set one field; write a Change node if the value actually changes."""
        cur = self._q(f"MATCH (n:R {{id: $id}}) RETURN n.{field} AS v", id=node_id)[0]["v"]
        return bool(self._set_many([{"id": node_id, "field": field, "to": to, "old": cur, "event": event,
                                     "cause": cause, "extra": extra}]))

    def _set_many(self, changes: list[dict]) -> list[str]:
        """Batched ``_set``: same effect and the same Change ids as calling it in order.

        Each change: {id, field, to, old, event, cause, extra}. ``old`` must be the current
        value (callers have just read it); entries where old == to are skipped.
        """
        todo = [c for c in changes if c["old"] != c["to"]]
        if not todo:
            return []
        # previous values of side properties (extra), so history can be rewound exactly
        with_extra = sorted({c["id"] for c in todo if c.get("extra")})
        props = {r["id"]: r["p"] for r in self._q(
            "UNWIND $ids AS i MATCH (n:R {id: i}) RETURN n.id AS id, properties(n) AS p", ids=with_extra)}

        end = self._q("MATCH (m:Meta {id: 'meta'}) SET m.seq = m.seq + $k RETURN m.seq AS s", k=len(todo))[0]["s"]
        start = end - len(todo) + 1
        now = self.clock()
        rows = []
        for i, c in enumerate(todo):
            seq = start + i
            rows.append({"id": c["id"], "props": {c["field"]: c["to"], **(c.get("extra") or {})},
                         "ch": f"ch-{seq}", "seq": seq, "field": c["field"],
                         "old": str(c["old"]) if c["old"] is not None else None, "new": str(c["to"]),
                         "event": c["event"], "cause": c.get("cause"),
                         "undo": json.dumps({k: props[c["id"]].get(k) for k in sorted(c["extra"])}, default=str)
                         if c.get("extra") else None})
        for i in range(0, len(rows), 2000):
            part = rows[i:i + 2000]
            self._q("UNWIND $rows AS r MATCH (n:R {id: r.id}) SET n += r.props", rows=part)
            self._q("UNWIND $rows AS r MATCH (n:R {id: r.id}) CREATE (:R:Change {id: r.ch, seq: r.seq, at: $at, "
                    "field: r.field, from: r.old, to: r.new, event: r.event, undo: r.undo})-[:ON]->(n)", rows=part, at=now)
            caused = [r for r in part if r["cause"]]
            if caused:
                self._q("UNWIND $rows AS r MATCH (c:R {id: r.ch}), (x:R {id: r.cause}) CREATE (c)-[:CAUSED_BY]->(x)",
                        rows=caused)
        return [c["id"] for c in todo]

    # ---------------------------------------------------------------- traversal
    def dependents(self, ids: Iterable[str]) -> set[str]:
        """All nodes that transitively rest on any of ``ids`` (frontier BFS, any depth)."""
        start = set(ids)
        seen: set[str] = set(start)
        frontier = sorted(start)
        while frontier:
            rows = self._q(
                f"UNWIND $ids AS i MATCH (x:R {{id: i}})<-[:{DEP}]-(n) RETURN DISTINCT n.id AS id",
                ids=frontier,
            )
            frontier = sorted(r["id"] for r in rows if r["id"] not in seen)
            seen.update(frontier)
        return seen - start

    def upstream(self, ids: Iterable[str]) -> tuple[set[str], list[tuple[str, str, str]]]:
        """Everything ``ids`` rests on, down to sources. Returns (nodes, edges)."""
        seen = set(ids)
        frontier = sorted(seen)
        edges: list[tuple[str, str, str]] = []
        while frontier:
            rows = self._q(
                f"UNWIND $ids AS i MATCH (x:R {{id: i}})-[r:{DEP}|FROM]->(u) "
                "RETURN x.id AS x, type(r) AS t, u.id AS u",
                ids=frontier,
            )
            edges += [(r["x"], r["t"], r["u"]) for r in rows]
            frontier = sorted({r["u"] for r in rows} - seen)
            seen.update(frontier)
        return seen, sorted(set(edges))

    def _nodes(self, ids: Iterable[str]) -> dict[str, dict]:
        rows = self._q(
            "UNWIND $ids AS i MATCH (n:R {id: i}) "
            "RETURN n.id AS id, [l IN labels(n) WHERE l <> 'R'][0] AS label, properties(n) AS p",
            ids=sorted(set(ids)),
        )
        return {r["id"]: {"label": r["label"], **r["p"]} for r in rows}

    def _topo(self, ids: set[str]) -> list[str]:
        """Order ``ids`` so every node comes after the nodes it rests on."""
        if not ids:
            return []
        rows = self._q(
            f"UNWIND $ids AS i MATCH (x:R {{id: i}})-[:{DEP}]->(u) WHERE u.id IN $ids RETURN x.id AS x, u.id AS u",
            ids=sorted(ids),
        )
        indeg = {i: 0 for i in ids}
        users: dict[str, list[str]] = {i: [] for i in ids}
        for r in rows:
            indeg[r["x"]] += 1
            users[r["u"]].append(r["x"])
        ready = sorted((i for i, d in indeg.items() if d == 0), key=id_key)
        out = []
        while ready:
            n = ready.pop(0)
            out.append(n)
            for m in users[n]:
                indeg[m] -= 1
                if indeg[m] == 0:
                    ready.append(m)
            ready.sort(key=id_key)
        if len(out) != len(ids):
            cyclic = sorted(set(ids) - set(out), key=id_key)
            raise PlumblineError(f"dependency cycle among: {', '.join(cyclic)}")
        return out

    def _worst_upstream(self, node_id: str) -> str:
        rows = self._q(
            f"MATCH (x:R {{id: $id}})-[:{DEP}]->(u) "
            "RETURN [l IN labels(u) WHERE l <> 'R'][0] AS label, properties(u) AS p",
            id=node_id,
        )
        worst = "ok"
        for r in rows:
            h = _health(r["label"], r["p"])
            if _RANK[h] > _RANK[worst]:
                worst = h
        return worst

    # ======================================================================
    # propagation
    # ======================================================================
    def _spread_stale(self, hit: Iterable[str], cause: str, event: str) -> dict:
        """Dependents of changed/refuted beliefs: beliefs go stale, decisions and tasks at risk."""
        report: dict[str, list[str]] = {"stale": [], "at_risk": []}
        nodes = self._nodes(self.dependents(hit))
        changes, kinds = [], {}
        for nid in sorted(nodes, key=id_key):
            n = nodes[nid]
            base = {"id": nid, "event": event, "cause": cause}
            if n["label"] in BELIEF and n.get("status") in ("valid", "unverified"):
                changes.append({**base, "field": "status", "to": "stale", "old": n["status"],
                                "extra": {"stale_from": "upstream", "prev_status": n["status"]}})
                kinds[nid] = "stale"
            elif n["label"] == "Decision" and n.get("status") == "valid":
                changes.append({**base, "field": "status", "to": "at_risk", "old": n["status"]})
                kinds[nid] = "at_risk"
            elif n["label"] == "Task":
                changes.append({**base, "field": "at_risk", "to": True, "old": n.get("at_risk")})
                kinds[nid] = "at_risk"
        for nid in self._set_many(changes):
            report[kinds[nid]].append(nid)
        risky_tasks = [n for n in report["at_risk"] if nodes[n]["label"] == "Task"]
        holders = self._q("UNWIND $ids AS i MATCH (a:Agent)-[c:CLAIMED]->(t:Task {id: i}) WHERE c.until >= $now "
                          "RETURN a.id AS agent, t.id AS task", ids=risky_tasks, now=self.clock())
        for h in sorted(holders, key=lambda h: (id_key(h["task"]), h["agent"])):
            self._notify(h["agent"], h["task"], "at_risk",
                         f"Heads-up: {h['task']}, which you hold, is now at risk because {cause} changed and "
                         "what it rests on is being re-checked. Finish it; if the re-check contradicts it, the "
                         "task is reopened and you will be told.", cause)
        return report

    def _invalidate(self, assumption: str, cause: str, event: str) -> dict:
        """A contradicted assumption: dependent decisions invalid, done/claimed tasks reopen.

        Agents holding a reopened task get a notice, so they stop instead of finishing
        work against a decision that is already wrong.
        """
        report: dict[str, list[str]] = {"invalidated": [], "reopened": [], "untouched_open": []}
        nodes = self._nodes(self.dependents([assumption]))
        changes = []
        for nid in sorted(nodes, key=id_key):
            n = nodes[nid]
            base = {"id": nid, "event": event, "cause": cause, "field": "status", "old": n.get("status")}
            if n["label"] == "Decision" and n.get("status") not in ("invalid", "superseded"):
                changes.append({**base, "to": "invalid"})
                report["invalidated"].append(nid)
            elif n["label"] == "Task":
                if n.get("status") in ("done", "claimed"):
                    changes.append({**base, "to": "reopened", "extra": {
                        "redo": True, "rework": (n.get("rework") or 0) + 1, "at_risk": False}})
                    report["reopened"].append(nid)
                else:
                    report["untouched_open"].append(nid)
        holders = self._q("UNWIND $ids AS i MATCH (a:Agent)-[:CLAIMED]->(t:Task {id: i}) "
                          "RETURN a.id AS agent, t.id AS task", ids=report["reopened"])
        self._set_many(changes)
        if report["reopened"]:
            self._q("UNWIND $ids AS i MATCH ()-[c:CLAIMED]->(:Task {id: i}) DELETE c", ids=report["reopened"])
        for h in sorted(holders, key=lambda h: (id_key(h["task"]), h["agent"])):
            self._notify(h["agent"], h["task"], "reopened",
                         f"STOP: {h['task']} was reopened while you held it. "
                         f"{self._explain(h['task'], assumption, cause)} Your claim was released and "
                         "anything you complete for it now is discarded. Ask next_step for new work.",
                         cause)
        for nid in report["reopened"]:
            report.setdefault("outputs_stale", []).extend(self._stale_outputs(nid, event))
        return report

    def _explain(self, start: str, target: str, cause: str | None) -> str:
        """One sentence: the dependency path from ``start`` down to ``target`` and what broke it."""
        _, edges = self.upstream([start])
        nxt: dict[str, list[str]] = {}
        for a, _t, b in edges:
            nxt.setdefault(a, []).append(b)
        paths, seen = [[start]], {start}
        path = [start, target]
        while paths:
            cur = paths.pop(0)
            if cur[-1] == target:
                path = cur
                break
            for b in sorted(nxt.get(cur[-1], []), key=id_key):
                if b not in seen:
                    seen.add(b)
                    paths.append(cur + [b])
        nodes = self._nodes(path + ([cause] if cause else []))
        chain = " -> ".join(f'{i} "{nodes[i].get("text") or nodes[i].get("ref")}"' for i in path if i in nodes)
        by = f' was contradicted by {cause} "{nodes[cause].get("text")}"' if cause in nodes else " broke"
        return f"It rests on {chain}; {target}{by}."

    # ---------------------------------------------------------------- notices
    def _notify(self, agent: str, about: str, kind: str, text: str, cause: str | None = None) -> str:
        nid = self.store.next_id("n")
        self._q("MERGE (a:R:Agent {id: $a})", a=agent)
        self._q("MATCH (a:Agent {id: $a}), (x:R {id: $about}) "
                "CREATE (n:R:Notice {id: $id, agent: $a, about: $about, kind: $k, text: $t, cause: $c, "
                "at: $at, read: false})-[:FOR]->(a), (n)-[:ABOUT]->(x)",
                a=agent, about=about, id=nid, k=kind, t=text, c=cause, at=self.clock())
        return nid

    def notices(self, agent: str, mark_read: bool = True) -> list[dict]:
        """Unread notices for ``agent`` (oldest first); they are marked read unless told otherwise."""
        with self.store.tx():
            rows = self._q("MATCH (n:Notice {agent: $a, read: false}) RETURN n.id AS id, n.kind AS kind, "
                           "n.about AS about, n.text AS text, n.cause AS cause", a=agent)
            rows.sort(key=lambda r: id_key(r["id"]))
            if mark_read and rows:
                self._q("UNWIND $ids AS i MATCH (n:Notice {id: i}) SET n.read = true", ids=[r["id"] for r in rows])
            return rows

    def heartbeat(self, agent: str) -> int:
        """Extend every live claim of ``agent`` by its lease. Called on each tool call by that agent."""
        with self.store.tx():
            now = self.clock()
            rows = self._q("MATCH (:Agent {id: $a})-[c:CLAIMED]->() WHERE c.until >= $now "
                           "SET c.until = $now + coalesce(c.lease, $d) RETURN count(c) AS n",
                           a=agent, now=now, d=DEFAULT_LEASE)
            return rows[0]["n"] if rows else 0

    def _outputs(self, task: str) -> list[dict]:
        return self._q("MATCH (f:Fact)-[:FROM]->(:Source {kind: 'task', ref: $t}) "
                       "RETURN f.id AS id, f.status AS status, f.stale_from AS sf", t=task)

    def _stale_outputs(self, task: str, event: str) -> list[str]:
        """Outputs of reopened work are no longer trustworthy; the redo will supersede them."""
        outs = sorted(self._outputs(task), key=lambda o: id_key(o["id"]))
        hit = self._set_many([{"id": o["id"], "field": "status", "to": "stale", "old": o["status"],
                               "event": event, "cause": task,
                               "extra": {"stale_from": "rework", "prev_status": o["status"]}}
                              for o in outs if o["status"] in ("valid", "unverified")])
        if hit:
            self._spread_stale(hit, task, event)
        return hit

    def _reevaluate(self, ids: set[str], cause: str, event: str) -> list[str]:
        """After a re-confirmation: clear risk flags whose upstream is healthy again."""
        cleared = []
        for nid in self._topo(ids):
            n = self.get(nid)
            if _health(n["label"], n) != "risk" or self._worst_upstream(nid) != "ok":
                continue
            if n["label"] in BELIEF:
                if n.get("stale_from") != "upstream":
                    continue  # its own source changed: only verify() clears it
                self._set(nid, "status", n.get("prev_status") or "unverified", event, cause,
                          extra={"stale_from": None, "prev_status": None})
            elif n["label"] == "Decision":
                self._set(nid, "status", "valid", event, cause)
            elif n["label"] == "Task":
                self._set(nid, "at_risk", False, event, cause)
            cleared.append(nid)
        return cleared

    # ======================================================================
    # memory layer
    # ======================================================================
    def _source(self, spec: SourceSpec) -> str:
        """The Source node for ``spec``, created with its current hash if new.

        If an existing source's content has changed since it was last hashed, the hash is
        refreshed and the facts that rested on the old content go stale before the new fact
        is recorded. That keeps a fact remembered after re-reading a changed source current,
        instead of having the next ``check()`` flag it as stale too.
        """
        rows = self._q("MATCH (s:Source {kind: $k, ref: $r}) RETURN s.id AS id, s.hash AS hash, "
                       "s.sketch AS sketch", k=spec.kind, r=spec.ref)
        if not rows:
            h = src.hash_source(spec, self.root)
            sketch = src.source_sketch(spec) if h else None
            return self._create("Source", {"kind": spec.kind, "ref": spec.ref, "hash": h,
                                           "checked_at": self.clock() if h else None,
                                           **({"origin": spec.origin} if spec.origin else {}),
                                           **({"sketch": sketch} if sketch else {})})
        sid, old_hash = rows[0]["id"], rows[0]["hash"]
        new = src.hash_source(spec, self.root)
        self._describe_source(sid, spec, new, rows[0]["sketch"])
        plain = SourceSpec(spec.kind, spec.ref)
        if new is None or new == old_hash:
            return sid
        if old_hash is None:  # first successful fetch: baseline, not a change
            self._q("MATCH (n:R {id: $id}) SET n.hash = $h, n.checked_at = $t",
                    id=sid, h=new, t=self.clock())
            self._stale_facts(sid, plain, new, "source_changed", anchored_only=True)
            return sid
        self._source_changed(sid, plain, new, "source_changed")
        return sid

    def _describe_source(self, source_id: str, spec: SourceSpec, new_hash: str | None,
                         sketch: str | None) -> None:
        """Store a declared origin and the text sketch of a page that was just fetched."""
        if spec.origin:
            self._q("MATCH (n:R {id: $id}) SET n.origin = $o", id=source_id, o=spec.origin)
        fetched = src.source_sketch(spec) if new_hash else sketch
        if fetched != sketch:  # an unchanged page must not cause a write: the store may be read-only
            self._q("MATCH (n:R {id: $id}) SET n.sketch = $s", id=source_id, s=fetched)

    def _anchor(self, fact_id: str, specs: list[SourceSpec]) -> None:
        """Store what parts of its sources a fact rests on. A source also given without an anchor counts whole."""
        by_source: dict[tuple[str, str], list[SourceSpec]] = {}
        for s in specs:
            by_source.setdefault((s.kind, s.ref), []).append(s)
        for (kind, ref), group in by_source.items():
            if not all(s.quote or s.symbol for s in group):
                continue
            if kind == "url":  # another page may have been fetched since
                src.hash_source(group[0], self.root)
            text = src.source_text(group[0], self.root)
            if text is None and kind == "file":
                raise PlumblineError(f"{ref}: cannot read the file to find the anchor in it")
            try:
                found = [anchors.create(*(("quote", s.quote) if s.quote else ("symbol", s.symbol)), text)
                         for s in group]
            except anchors.AnchorError as e:
                raise PlumblineError(f"{ref}: {e}") from e
            self._save_anchors(fact_id, self._q("MATCH (s:Source {kind: $k, ref: $r}) RETURN s.id AS id",
                                                k=kind, r=ref)[0]["id"], found, found)

    def _save_anchors(self, fact_id: str, source_id: str, stored: list[dict], seen: Any = None) -> None:
        """``seen`` identifies what the source said at the last check; Keystone compares it over time."""
        self._q("MATCH (:Fact {id: $f})-[r:FROM]->(:Source {id: $s}) SET r.anchors = $a", f=fact_id, s=source_id,
                a=json.dumps(stored, sort_keys=True))
        if seen is not None:
            self._q("MATCH (:Fact {id: $f})-[r:FROM]->(:Source {id: $s}) SET r.seen = $h", f=fact_id, s=source_id,
                    h=src.digest(json.dumps(seen, sort_keys=True), line_based=True))

    def _source_changed(self, source_id: str, spec: SourceSpec, new_hash: str,
                        event: str) -> tuple[list[str], list[str], list[str]]:
        """Record a source's new hash, mark the facts resting on the old content stale.

        Returns (stale, at_risk, kept); ``kept`` are the facts whose anchor still holds.
        """
        self._set(source_id, "hash", new_hash, event, None, extra={"checked_at": self.clock()})
        return self._stale_facts(source_id, spec, new_hash, event)

    def _stale_facts(self, source_id: str, spec: SourceSpec, new_hash: str, event: str,
                     anchored_only: bool = False) -> tuple[list[str], list[str], list[str]]:
        facts, kept, stale = [], [], []
        excerpts: dict[str, tuple[str, str]] = {}
        text = src.source_text(spec, self.root)
        for r in self._q("MATCH (f:Fact)-[r:FROM]->(:Source {id: $id}) RETURN f.id AS id, r.anchors AS anchors",
                         id=source_id):
            if not r["anchors"]:
                if not anchored_only:
                    facts.append(r["id"])
                continue
            stored = json.loads(r["anchors"])
            now = [(a, *anchors.compare(a, text)) for a in stored]
            if all(ok for _, ok, _ in now):
                kept.append(r["id"])
                continue
            facts.append(r["id"])
            whole = any(a["content"] is None for a in stored)
            self._save_anchors(r["id"], source_id, stored, [[n for _, _, n in now], new_hash if whole else None])
            lost = [(a["content"], n) for a, ok, n in now if not ok and a["content"] is not None]
            if lost:
                excerpts[r["id"]] = ("\n".join(o for o, _ in lost), "\n".join(n or "(not found)" for _, n in lost))
        for f in sorted(facts, key=id_key):
            cur = self.get(f)
            if cur["status"] != "contradicted" and self._set(
                    f, "status", "stale", event, source_id,
                    extra={"stale_from": "source",
                           "prev_status": cur.get("prev_status") or cur["status"]}):
                stale.append(f)
                if f in excerpts:
                    seq = self._q("MATCH (m:Meta {id: 'meta'}) RETURN m.seq AS s")[0]["s"]
                    self._q("MATCH (c:R {id: $id}) SET c.excerpt_from = $a, c.excerpt_to = $b",
                            id=f"ch-{seq}", a=excerpts[f][0], b=excerpts[f][1])
            elif cur["status"] == "stale" and cur.get("stale_from") == "upstream":
                self._q("MATCH (n:R {id: $id}) SET n.stale_from = 'source'", id=f)
        sub = self._spread_stale(facts, source_id, event)
        return stale + sub["stale"], sub["at_risk"], sorted(kept, key=id_key)

    def _fact_refs(self, fact_id: str) -> list[tuple[str, str]]:
        """What a fact rests on, as sorted (kind, ref) pairs; derived-from facts have kind ``fact``."""
        row = self._q("MATCH (f:Fact {id: $id}) OPTIONAL MATCH (f)-[:FROM]->(s:Source) "
                      "OPTIONAL MATCH (f)-[:DERIVED_FROM]->(d:Fact) "
                      "RETURN collect(DISTINCT [s.kind, s.ref]) AS s, collect(DISTINCT d.id) AS d", id=fact_id)[0]
        return sorted({(k, r) for k, r in row["s"] if k} | {("fact", d) for d in row["d"] if d})

    def remember(self, text: str, sources: Iterable[SourceSpec | str] = (), agent: str | None = None,
                 dedupe: bool = True, confidence: float | None = None) -> str:
        """Store a fact linked to its sources. Strings in ``sources`` are fact ids it derives from.

        ``agent`` records who wrote it and ``confidence`` (0 to 1) how sure they are. Remembering the same text from the same sources again
        returns the existing fact (while it is valid or unverified) instead of a duplicate;
        ``dedupe=False`` always creates a new one.
        """
        specs = [s for s in sources if isinstance(s, SourceSpec)]
        derived = [s for s in sources if isinstance(s, str)]
        confidence = _confidence(confidence)
        with self.store.tx():
            for d in derived:
                self._expect(d, "Fact")
            refs = sorted({(s.kind, s.ref) for s in specs} | {("fact", d) for d in derived})
            for row in (self._q("MATCH (f:Fact {text: $t}) WHERE f.status IN ['valid', 'unverified'] "
                                "RETURN f.id AS id", t=text) if dedupe else []):
                if self._fact_refs(row["id"]) == refs:
                    for s in specs:
                        if s.origin:  # an origin declared later still counts
                            self._q("MATCH (n:Source {kind: $k, ref: $r}) SET n.origin = $o",
                                    k=s.kind, r=s.ref, o=s.origin)
                    self._anchor(row["id"], specs)
                    return row["id"]
            status = "valid" if any(s.hashed for s in specs) else "unverified"
            fid = self._create("Fact", {"text": text, "status": status, **({"by": agent} if agent else {}),
                                        **({"confidence": confidence} if confidence is not None else {})})
            for spec in specs:
                self._link(fid, "FROM", self._source(spec))
            self._anchor(fid, specs)
            for d in derived:
                self._link(fid, "DERIVED_FROM", d)
            if derived and self._worst_upstream(fid) != "ok":
                self._set(fid, "status", "stale", "remember", None,
                          extra={"stale_from": "upstream", "prev_status": status})
            return fid

    RECALL_KINDS = ("Fact", "Assumption", "Decision", "Task", "Note", "Question", "Handoff", "Lesson")
    DEFAULT_RECALL = ("Fact", "Assumption", "Decision")   # Task and Note only when asked for
    _WARN = {"stale": "STALE: something this rests on changed. Re-check before relying on it.",
             "contradicted": "CONTRADICTED: known to be false. Do not use.",
             "superseded": "SUPERSEDED: replaced by newer work. Do not use.",
             "at_risk": "AT RISK: something it rests on is being re-checked.",
             "invalid": "INVALID: rests on something that turned out false. Do not act on it."}

    def recall(self, query: str, limit: int = 5, kinds: Iterable[str] | None = None) -> list[dict]:
        """Full-text search over facts, assumptions and decisions ("what did we decide about X").

        Every hit carries its kind, status and what it rests on; anything not safe to use
        carries a warning.
        """
        terms = " ".join(re.findall(r"\w+", query))
        kinds = [k for k in (kinds or self.DEFAULT_RECALL) if k in self.RECALL_KINDS]
        if not terms or not kinds:
            return []
        hits: list[dict] = []
        for kind in kinds:
            if kind in ("Note", "Handoff", "Question"):
                rows = self._q(
                    f"MATCH (n:{kind}) SEARCH n IN (FULLTEXT INDEX {kind.lower()}_text FOR $q LIMIT $k) "
                    "SCORE AS score OPTIONAL MATCH (n)-[:ABOUT]->(x) "
                    "RETURN n.id AS id, n.text AS text, n.status AS status, score, n.by AS by, "
                    "collect(x.id) AS about", q=terms, k=limit)
                for r in rows:
                    r.update(kind=kind, sources=[])
                    if kind == "Note":
                        r["about"] = r["about"][0] if r["about"] else None
                    if r.get("by") is None:
                        r.pop("by", None)
                hits += rows
                continue
            label = "Fact" if kind == "Lesson" else kind
            rows = self._q(
                f"MATCH (n:{label}) SEARCH n IN (FULLTEXT INDEX {label.lower()}_text FOR $q LIMIT $k) "
                "SCORE AS score "
                f"OPTIONAL MATCH (n)-[:FROM|{DEP}]->(u) "
                "RETURN n.id AS id, n.text AS text, n.status AS status, score, "
                + ", ".join(f"n.{o} AS {o}" for o in _OPTIONAL) + ", "
                "collect(u {.id, .kind, .ref, .text}) AS rests_on",
                q=terms, k=limit * 5 if kind == "Lesson" else limit)
            if kind == "Lesson":
                rows = [r for r in rows if r.get("type") == "lesson"][:limit]
            for r in rows:
                r["kind"] = kind
                for o in _OPTIONAL:
                    if r.get(o) is None:
                        r.pop(o, None)
                ups = sorted((u for u in r.pop("rests_on") if u), key=lambda u: id_key(u["id"]))
                r["sources"] = [{k: u[k] for k in ("id", "kind", "ref")} for u in ups if u.get("ref")]
                if kind not in ("Fact", "Lesson"):
                    r["rests_on"] = [{"id": u["id"], "text": u.get("text")} for u in ups if not u.get("ref")]
                if r["status"] in self._WARN:
                    r["warning"] = self._WARN[r["status"]]
            hits += rows
        # Relevance first; for equally relevant hits a usable belief beats a stale one, and a
        # stale one beats a contradicted/superseded one, instead of relying on id order.
        rank = {"contradicted": 2, "invalid": 2, "superseded": 2, "stale": 1, "at_risk": 1}
        hits.sort(key=lambda r: (-r["score"], rank.get(r.get("status"), 0), id_key(r["id"])))
        return hits[:limit]

    def check(self) -> dict:
        """Re-hash file and url sources; changed sources make dependents stale."""
        report: dict[str, list[str]] = {"changed_sources": [], "stale": [], "at_risk": []}
        with self.store.tx():
            sources = self._q(
                "MATCH (s:Source) WHERE s.kind IN ['file', 'url'] RETURN s.id AS id, s.kind AS kind, "
                "s.ref AS ref, s.hash AS hash, s.sketch AS sketch ORDER BY s.created_at, s.id"
            )
            for s in sorted(sources, key=lambda s: id_key(s["id"])):
                spec = SourceSpec(s["kind"], s["ref"])
                new = src.hash_source(spec, self.root)
                if new is None:        # page unreachable right now: unknown, not changed
                    report.setdefault("unreachable", []).append(s["id"])
                    continue
                self._describe_source(s["id"], spec, new, s["sketch"])
                if new == s["hash"]:
                    continue
                if s["hash"] is None:  # first successful fetch: this is the baseline, not a change
                    self._q("MATCH (n:R {id: $id}) SET n.hash = $h, n.checked_at = $t",
                            id=s["id"], h=new, t=self.clock())
                    stale, at_risk, _ = self._stale_facts(s["id"], spec, new, "source_changed", anchored_only=True)
                    report["stale"] += stale
                    report["at_risk"] += at_risk
                    continue
                report["changed_sources"].append(s["id"])
                stale, at_risk, kept = self._source_changed(s["id"], spec, new, "source_changed")
                if kept:
                    report.setdefault("kept", []).extend(kept)
                report["stale"] += stale
                report["at_risk"] += at_risk
        return report

    def verify(self, node_id: str, still_true: bool, note: str = "", agent: str | None = None,
               confidence: float | None = None) -> dict:
        """Result of a re-check. True re-confirms (nothing reopens); False contradicts.

        ``agent`` records who re-checked it (and when); ``confidence`` (0 to 1) how sure they are.
        """
        trust: dict[str, Any] = {}
        if agent:
            trust.update(verified_by=agent, verified_at=self.clock())
        if _confidence(confidence) is not None:
            trust["confidence"] = float(confidence)
        with self.store.tx():
            node = self._expect(node_id, *BELIEF)
            if trust:
                self._q("MATCH (n:R {id: $id}) SET n += $p", id=node_id, p=trust)
            self._q("MATCH ()-[c:CLAIMED]->(:R {id: $id}) DELETE c", id=node_id)
            if node["status"] == "contradicted" and still_true:
                raise PlumblineError(f"{node_id} is contradicted; record a new memory instead")
            if still_true:
                if node["label"] == "Fact" and node["status"] == "stale":
                    self._rebase_anchors(node_id)
                self._set(node_id, "status", "valid", "verified", None,
                          extra={"stale_from": None, "prev_status": None, "note": note or None})
                cleared = self._reevaluate(self.dependents([node_id]), node_id, "reconfirmed")
                return {"id": node_id, "status": "valid", "cleared": cleared}
            self._set(node_id, "status", "contradicted", "refuted", None,
                      extra={"stale_from": None, "prev_status": None, "note": note or None})
            if node["label"] == "Assumption":
                return {"id": node_id, "status": "contradicted", **self._invalidate(node_id, node_id, "contradicted")}
            return {"id": node_id, "status": "contradicted", **self._spread_stale([node_id], node_id, "refuted")}

    def _rebase_anchors(self, fact_id: str) -> None:
        """A confirmed fact now rests on what its anchors say today."""
        for r in self._q("MATCH (:Fact {id: $id})-[r:FROM]->(s:Source) WHERE r.anchors IS NOT NULL "
                         "RETURN s.id AS id, s.kind AS kind, s.ref AS ref, r.anchors AS anchors", id=fact_id):
            spec = SourceSpec(r["kind"], r["ref"])
            if spec.kind == "url" and src.hash_source(spec, self.root) is None:
                continue  # unreachable: keep what we have
            text, stored = src.source_text(spec, self.root), json.loads(r["anchors"])
            now = [anchors.rebase(a, text) for a in stored]
            if now != stored:
                self._save_anchors(fact_id, r["id"], now)

    def why(self, node_id: str, history_limit: int | None = 20) -> dict:
        with self.store.tx():
            self.get(node_id)
            ids, edges = self.upstream([node_id])
            nodes = self._nodes(ids)
            history = self._q(
                "UNWIND $ids AS i MATCH (c:Change)-[:ON]->(n:R {id: i}) "
                "OPTIONAL MATCH (c)-[:CAUSED_BY]->(x) "
                "RETURN c.seq AS seq, c.at AS at, n.id AS node, c.field AS field, c.from AS from, "
                "c.to AS to, c.event AS event, x.id AS cause, c.excerpt_from AS excerpt_from, "
                "c.excerpt_to AS excerpt_to ORDER BY seq DESC",
                ids=sorted(ids),
            )
            history = [{k: v for k, v in h.items() if v is not None or not k.startswith("excerpt_")} for h in history]
            quoted = self._q("UNWIND $ids AS i MATCH (f:Fact {id: i})-[r:FROM]->(s:Source) WHERE r.anchors IS NOT NULL "
                             "RETURN f.id AS f, s.id AS s, r.anchors AS a", ids=sorted(ids))
        parts = {(q["f"], q["s"]): [{a["kind"]: a["value"]} for a in json.loads(q["a"]) if a["content"] is not None]
                 for q in quoted}
        chain = [
            {k: v for k, v in n.items() if k in ("id", "label", "text", "status", "kind", "ref", "at_risk", *_OPTIONAL)}
            for n in sorted(nodes.values(), key=lambda n: id_key(n["id"]))
        ]
        total = len(history)
        if history_limit is not None:
            history = history[:history_limit]
        return {"id": node_id, "chain": chain,
                "edges": [{"from": a, "type": t, "to": b,
                           **({"rests_on": parts[a, b]} if t == "FROM" and parts.get((a, b)) else {})}
                          for a, t, b in edges], "history": history,
                "history_total": total}

    # ======================================================================
    # coordination layer
    # ======================================================================
    def affects(self, node_id: str, files: Iterable[str]) -> dict:
        """Say which files depend on a belief, decision or task (replaces the earlier list; [] clears it).

        ``files`` are paths or patterns relative to the project root. While what they depend on is weak,
        the Claude Code hook refuses edits to them (see plumbline.guard).
        """
        patterns = self._patterns(files)
        with self.store.tx():
            self._expect(node_id, *BELIEF, "Decision", "Task")
            self._q("MATCH (n:R {id: $id}) SET n.affects = $a", id=node_id, a=patterns or None)
        return {"id": node_id, "affects": patterns}

    @staticmethod
    def _patterns(files: Iterable[str] | None) -> list[str]:
        try:
            return guard.clean_patterns(files or [])
        except ValueError as e:
            raise PlumblineError(str(e)) from e

    def assume(self, text: str, supported_by: Iterable[str] = (), affects: Iterable[str] | None = None) -> str:
        patterns = self._patterns(affects)
        with self.store.tx():
            support = list(supported_by)
            for f in support:
                self._expect(f, "Fact")
            aid = self._create("Assumption", {"text": text, "status": "unverified",
                                              **({"affects": patterns} if patterns else {})})
            for f in support:
                self._link(aid, "SUPPORTED_BY", f)
            if self._worst_upstream(aid) != "ok":
                self._set(aid, "status", "stale", "assume", None,
                          extra={"stale_from": "upstream", "prev_status": "unverified"})
            return aid

    def decide(self, text: str, rests_on: Iterable[str], supersedes: str | None = None,
               rationale: str | None = None, alternatives: Iterable[str] | None = None,
               affects: Iterable[str] | None = None) -> str:
        """Record a decision. ``rationale`` says why; ``alternatives`` lists what was considered and
        rejected (e.g. "Graphly: no free tier"), so a later re-plan does not rediscover them.
        ``affects`` lists the files that depend on it; a replacement takes over the old decision's list
        unless it is given its own."""
        patterns = self._patterns(affects)
        alts = [str(a) for a in alternatives or []]
        extra = {**({"rationale": rationale} if rationale else {}), **({"alternatives": alts} if alts else {})}
        with self.store.tx():
            ups = list(rests_on)
            for u in ups:
                self._expect(u, "Assumption", "Decision")
            if supersedes and affects is None:
                patterns = self._expect(supersedes, "Decision").get("affects") or []
            did = self._create("Decision", {"text": text, "status": "valid", **extra,
                                            **({"affects": patterns} if patterns else {})})
            for u in ups:
                self._link(did, "RESTS_ON", u)
            worst = self._worst_upstream(did)
            if worst != "ok":
                self._set(did, "status", "invalid" if worst == "broken" else "at_risk", "decide", None)
            if supersedes:
                self._expect(supersedes, "Decision")
                self._set(supersedes, "status", "superseded", "superseded", did)
                self._link(did, "SUPERSEDES", supersedes)
                tasks = self._q("MATCH (t:Task)-[r:IMPLEMENTS]->(:Decision {id: $d}) DELETE r RETURN t.id AS id",
                                d=supersedes)
                self._bump_structure()
                for t in tasks:
                    self._link(t["id"], "IMPLEMENTS", did)
                    # logged, so history (and the viewer's timeline) shows where the task used to point
                    self._set(t["id"], "implements", did, "replanned", did)
            return did

    def add_task(self, text: str, implements: str, depends_on: Iterable[str] = (),
                 affects: Iterable[str] | None = None) -> str:
        patterns = self._patterns(affects)
        with self.store.tx():
            self._expect(implements, "Decision")
            deps = list(depends_on)
            for t in deps:
                self._expect(t, "Task")
            tid = self._create("Task", {"text": text, "status": "open", "redo": False, "rework": 0,
                                        "at_risk": False, "implements": implements,
                                        **({"affects": patterns} if patterns else {})})
            self._link(tid, "IMPLEMENTS", implements)
            for t in deps:
                self._link(tid, "DEPENDS_ON", t)
            if self._worst_upstream(tid) != "ok":
                self._q("MATCH (t:R {id: $id}) SET t.at_risk = true", id=tid)
            return tid

    def contradict(self, fact: str, assumption: str) -> dict:
        with self.store.tx():
            self._expect(fact, "Fact")
            a = self._expect(assumption, "Assumption")
            self._link(fact, "CONTRADICTS", assumption)
            self._q("MATCH ()-[c:CLAIMED]->(:R {id: $id}) DELETE c", id=assumption)
            if a["status"] == "contradicted":
                return {"id": assumption, "status": "contradicted", "invalidated": [], "reopened": [],
                        "untouched_open": []}
            self._set(assumption, "status", "contradicted", "contradicted", fact,
                      extra={"stale_from": None, "prev_status": None})
            return {"id": assumption, "status": "contradicted", **self._invalidate(assumption, fact, "contradicted")}

    def retitle(self, node_id: str, text: str, cause: str | None = None) -> dict:
        """Change a node's text (a task re-scoped after a re-plan, a typo in a fact); logged as a Change.
        It does not re-check anything: for a fact whose meaning changed, remember the new one and
        ``verify`` the old one false."""
        with self.store.tx():
            self._expect(node_id, "Task", "Decision", "Assumption", "Fact")
            self._set(node_id, "text", text, "retitled", cause)
            return {"id": node_id, "text": text}

    def forget(self, node_id: str) -> dict:
        """Erase a fact, note, question or handoff for good (a leaked secret, a wrong statement).

        What rested on a fact is flagged first (its basis is gone, so it needs a re-check), then the
        fact, its history, the notes about it and any source only it used are deleted. The text
        is not kept anywhere in the store. To merely mark a fact wrong, use ``verify(id, False)``.
        """
        with self.store.tx():
            node = self._expect(node_id, "Fact", "Note", "Question", "Handoff")
            report: dict[str, Any] = {"id": node_id, "forgotten": True, "stale": [], "at_risk": []}
            if node["label"] == "Fact":
                report.update({k: v for k, v in self._spread_stale([node_id], node_id, "forgotten").items()})
                orphans = [r["id"] for r in self._q(
                    "MATCH (:Fact {id: $id})-[:FROM]->(s:Source) WHERE NOT EXISTS "
                    "{ MATCH (o:Fact)-[:FROM]->(s) WHERE o.id <> $id } RETURN s.id AS id", id=node_id)]
            else:
                orphans = []
            self._q("MATCH (x:Note)-[:ABOUT]->(:R {id: $id}) DETACH DELETE x", id=node_id)
            self._q("MATCH (c:Change)-[:ON]->(:R {id: $id}) DETACH DELETE c", id=node_id)
            self._q("MATCH (n:Notice {about: $id}) DETACH DELETE n", id=node_id)
            self._q("MATCH (n:R {id: $id}) DETACH DELETE n", id=node_id)
            if orphans:
                self._q("UNWIND $ids AS i MATCH (c:Change)-[:ON]->(:R {id: i}) DETACH DELETE c", ids=orphans)
                self._q("UNWIND $ids AS i MATCH (s:Source {id: i}) DETACH DELETE s", ids=orphans)
            self._bump_structure()
            return report

    # ---------------------------------------------------------------- lessons, questions, handoffs
    def lesson(self, tried: str, outcome: str, sources: Iterable[SourceSpec | str] = (),
               agent: str | None = None, confidence: float | None = None) -> str:
        """Record a dead end: what was tried and why it did not work, so nobody repeats it.

        A lesson is a fact, so it goes stale when what it rests on changes (the bug that made the
        approach fail may be fixed): then it is a re-check, not a ban. Find lessons with
        ``recall(query, kinds=["Lesson"])`` before trying something.
        """
        with self.store.tx():
            fid = self.remember(f"Tried: {tried}. Result: {outcome}", sources, agent, confidence=confidence)
            self._q("MATCH (n:Fact {id: $id}) SET n.type = 'lesson', n.tried = $t, n.outcome = $o",
                    id=fid, t=tried, o=outcome)
            return fid

    def ask(self, text: str, about: Iterable[str] = (), blocks: Iterable[str] = (),
            agent: str | None = None) -> str:
        """Record an open question. ``blocks`` lists tasks nobody should start until it is answered."""
        about, blocks = list(about), list(blocks)
        with self.store.tx():
            for i in about:
                self.get(i)
            for t in blocks:
                self._expect(t, "Task")
            qid = self._create("Question", {"text": text, "status": "open", **({"by": agent} if agent else {})})
            for i in about:
                self._link(qid, "ABOUT", i)
            for t in blocks:
                self._link(qid, "BLOCKS", t)
            return qid

    def answer(self, question: str, text: str | None = None, fact: str | None = None,
               sources: Iterable[SourceSpec | str] = (), agent: str | None = None) -> dict:
        """Answer a question with a new fact (``text`` and its ``sources``) or an existing one (``fact``)."""
        if (text is None) == (fact is None):
            raise PlumblineError("give either text or fact")
        with self.store.tx():
            q = self._expect(question, "Question")
            if q["status"] != "open":
                raise PlumblineError(f"{question} is already {q['status']}")
            if fact is not None:
                self._expect(fact, "Fact")
            fid = fact if fact is not None else self.remember(text, sources, agent)
            self._link(question, "ANSWERED_BY", fid)
            self._set(question, "status", "answered", "answered", fid)
            freed = [r["id"] for r in self._q("MATCH (:Question {id: $id})-[:BLOCKS]->(t:Task) RETURN t.id AS id",
                                              id=question)]
            return {"id": question, "status": "answered", "answer": fid,
                    "unblocked": sorted((t for t in freed if not self._blocked(t)), key=id_key)}

    def dismiss_question(self, question: str, reason: str = "", agent: str | None = None) -> dict:
        """Close a question nobody needs answered any more; what it blocked is released."""
        with self.store.tx():
            q = self._expect(question, "Question")
            if q["status"] != "open":
                raise PlumblineError(f"{question} is already {q['status']}")
            self._set(question, "status", "dropped", "dropped", None)
            if reason:
                self.note(agent or "unknown", question, reason)
            freed = [r["id"] for r in self._q("MATCH (:Question {id: $id})-[:BLOCKS]->(t:Task) RETURN t.id AS id",
                                              id=question)]
            return {"id": question, "status": "dropped",
                    "unblocked": sorted((t for t in freed if not self._blocked(t)), key=id_key)}

    def questions(self, status: str | None = "open") -> list[dict]:
        """Questions (default: the open ones) with what they are about and which tasks they block."""
        with self.store.tx():
            rows = self._q("MATCH (q:Question) WHERE $s IS NULL OR q.status = $s "
                           "OPTIONAL MATCH (q)-[:ABOUT]->(a) OPTIONAL MATCH (q)-[:BLOCKS]->(t:Task) "
                           "OPTIONAL MATCH (q)-[:ANSWERED_BY]->(f) "
                           "RETURN q.id AS id, q.text AS text, q.status AS status, q.by AS by, "
                           "collect(DISTINCT a.id) AS about, collect(DISTINCT t.id) AS blocks, "
                           "collect(DISTINCT f.id) AS answers", s=status)
            for r in rows:
                r["about"] = sorted(r["about"], key=id_key)
                r["blocks"] = sorted(r.pop("blocks"), key=id_key)
                r["answer"] = (r.pop("answers") or [None])[0]
                if r["by"] is None:
                    r.pop("by")
            return sorted(rows, key=lambda r: id_key(r["id"]))

    def handoff(self, agent: str, summary: str, about: Iterable[str] = ()) -> str:
        """Leave a summary for whoever works next: where things stand, what is half done, what to do."""
        about = list(about)
        with self.store.tx():
            for i in about:
                self.get(i)
            hid = self._create("Handoff", {"text": summary, "by": agent})
            for i in about:
                self._link(hid, "ABOUT", i)
            return hid

    def handoffs(self, limit: int = 3) -> list[dict]:
        """The latest handoffs, newest first."""
        with self.store.tx():
            rows = self._q("MATCH (h:Handoff) OPTIONAL MATCH (h)-[:ABOUT]->(a) "
                           "RETURN h.id AS id, h.text AS text, h.by AS by, h.created_at AS at, "
                           "collect(a.id) AS about")
            for r in rows:
                r["about"] = sorted(r["about"], key=id_key)
            return sorted(rows, key=lambda r: id_key(r["id"]), reverse=True)[:limit]

    # ---------------------------------------------------------------- leases
    def _expire(self) -> None:
        self._q("MATCH ()-[c:CLAIMED]->() WHERE c.until < $now DELETE c", now=self.clock())

    def _holder(self, node_id: str) -> str | None:
        rows = self._q("MATCH (a:Agent)-[c:CLAIMED]->(:R {id: $id}) WHERE c.until >= $now RETURN a.id AS a",
                       id=node_id, now=self.clock())
        return rows[0]["a"] if rows else None

    def _blocked(self, task: str) -> bool:
        """Unfinished dependencies, the decision it implements is invalid (re-plan first), or an open question blocks it."""
        if self._q("MATCH (:Task {id: $id})-[:DEPENDS_ON]->(d:Task) WHERE d.status <> 'done' "
                   "RETURN d.id AS id LIMIT 1", id=task):
            return True
        if self._q("MATCH (:Task {id: $id})-[:IMPLEMENTS]->(d:Decision {status: 'invalid'}) "
                   "RETURN d.id AS id LIMIT 1", id=task):
            return True
        return bool(self._q("MATCH (q:Question {status: 'open'})-[:BLOCKS]->(:Task {id: $id}) "
                            "RETURN q.id AS id LIMIT 1", id=task))

    def claim(self, agent: str, node_id: str, lease: float = DEFAULT_LEASE) -> dict:
        with self.store.tx():
            node = self._expect(node_id, "Task", *BELIEF)
            self._expire()
            holder = self._holder(node_id)
            if holder and holder != agent:
                return {"claimed": False, "reason": f"held by {holder}"}
            if node["label"] == "Task":
                if node["status"] == "done":
                    return {"claimed": False, "reason": "task is done"}
                if self._blocked(node_id):
                    return {"claimed": False, "reason": "blocked: dependencies not done, decision invalid or an open question"}
            self._q("MERGE (a:R:Agent {id: $a})", a=agent)
            self._q("MATCH (:Agent {id: $a})-[c:CLAIMED]->(:R {id: $id}) DELETE c", a=agent, id=node_id)
            until = self.clock() + lease
            self._q("MATCH (a:Agent {id: $a}), (n:R {id: $id}) CREATE (a)-[:CLAIMED {until: $u, lease: $l}]->(n)",
                    a=agent, id=node_id, u=until, l=lease)
            if node["label"] == "Task":
                self._set(node_id, "status", "claimed", "claimed", None)
            return {"claimed": True, "id": node_id, "agent": agent, "until": until}

    def release(self, agent: str, node_id: str, note: str = "") -> dict:
        """Give up a claim; an optional note (e.g. partial progress) is left for the next agent.

        A released task goes back to ``open`` (``reopened`` after a redo) instead of staying
        ``claimed`` with nobody holding it.
        """
        with self.store.tx():
            rows = self._q("MATCH (:Agent {id: $a})-[c:CLAIMED]->(:R {id: $id}) DELETE c RETURN count(*) AS n",
                           a=agent, id=node_id)
            released = bool(rows and rows[0]["n"])
            if released:
                task = self._q("MATCH (t:Task {id: $id}) RETURN t.status AS status, t.redo AS redo", id=node_id)
                if task and task[0]["status"] == "claimed":
                    self._set(node_id, "status", "reopened" if task[0]["redo"] else "open", "released", None)
            if note:
                self.note(agent, node_id, note)
            return {"released": released}

    def note(self, agent: str, about: str, text: str) -> dict:
        """Leave a note on a node for whoever works on it or on what rests on it next."""
        with self.store.tx():
            self.get(about)
            nid = self.store.next_id("note")
            self._q("MATCH (x:R {id: $about}) CREATE (:R:Note {id: $id, text: $t, by: $a, at: $at})-[:ABOUT]->(x)",
                    about=about, id=nid, t=text, a=agent, at=self.clock())
            return {"id": nid, "about": about}

    def _notes(self, ids: Iterable[str], limit: int = 10) -> list[dict]:
        rows = self._q("UNWIND $ids AS i MATCH (n:Note)-[:ABOUT]->(x:R {id: i}) "
                       "RETURN n.id AS id, x.id AS about, n.by AS by, n.text AS text", ids=sorted(set(ids)))
        return sorted(rows, key=lambda r: id_key(r["id"]))[-limit:]

    def complete(self, agent: str, task: str, outputs: Iterable[str] = ()) -> dict:
        with self.store.tx():
            t = self._expect(task, "Task")
            self._expire()
            if self._holder(task) != agent:
                gone = self._q("MATCH (n:Notice {agent: $a, about: $t, kind: 'reopened'}) "
                               "WHERE coalesce(n.handled, false) = false RETURN n.id AS id, n.text AS text",
                               a=agent, t=task)
                if gone:
                    self._q("UNWIND $ids AS i MATCH (n:Notice {id: i}) SET n.handled = true, n.read = true",
                            ids=[g["id"] for g in gone])
                    return {"id": task, "status": "discarded", "outputs": [],
                            "reason": sorted(gone, key=lambda g: id_key(g["id"]))[-1]["text"]}
                raise PlumblineError(f"{agent} does not hold a live claim on {task}")
            self._q("MATCH ()-[c:CLAIMED]->(:Task {id: $id}) DELETE c", id=task)
            for o in self._outputs(task):
                if o["status"] == "stale" and o["sf"] == "rework":
                    self._set(o["id"], "status", "superseded", "redone", task,
                              extra={"stale_from": None, "prev_status": None})
            self._set(task, "status", "done", "completed", None, extra={"redo": False, "done_by": agent})
            spec = SourceSpec("task", task)
            facts = []
            for text in outputs:
                fid = self._create("Fact", {"text": text, "status": "valid"})
                self._link(fid, "FROM", self._source(spec))
                facts.append(fid)
            return {"id": task, "status": "done", "outputs": facts, "was_redo": bool(t.get("redo"))}

    # ---------------------------------------------------------------- ranking
    def exposure(self, node_id: str) -> int:
        with self.store.tx():
            self.get(node_id)
            return self._exposure(node_id)

    def riskiest(self, n: int = 5) -> list[dict]:
        with self.store.tx():
            rows = self._q("MATCH (a:Assumption) WHERE a.status IN ['unverified', 'stale'] "
                           "RETURN a.id AS id, a.text AS text, a.status AS status")
            for r in rows:
                r["exposure"] = self._exposure(r["id"])
            rows.sort(key=lambda r: (-r["exposure"], id_key(r["id"])))
            return rows[:n]

    def next_step(self, agent: str, lease: float = DEFAULT_LEASE,
                  accept: Iterable[str] | None = None) -> dict:
        """Pick, claim and return the single most useful action for ``agent``.

        ``accept`` limits the actions this agent takes (a subset of ``ACTIONS``),
        e.g. a researcher that only re-checks and workers that only do tasks.
        """
        ok = set(accept) if accept is not None else set(ACTIONS)
        if ok - set(ACTIONS):
            raise PlumblineError(f"unknown actions: {sorted(ok - set(ACTIONS))}")
        with self.store.tx():
            self._expire()
            mine = self._q("MATCH (:Agent {id: $a})-[c:CLAIMED]->(n) "
                           "WHERE (n:Task AND n.status <> 'done') "
                           "OR ((n:Assumption OR n:Fact) AND n.status IN ['stale', 'unverified']) "
                           "RETURN n.id AS id, [l IN labels(n) WHERE l <> 'R'][0] AS label", a=agent)
            if mine:  # finish what you hold first
                m = sorted(mine, key=lambda r: id_key(r["id"]))[0]
                return self._action(agent, m["id"], m["label"], lease, resumed=True)

            free = "NOT EXISTS { MATCH (:Agent)-[c:CLAIMED]->(n) WHERE c.until >= $now }"
            tasks = self._q(f"MATCH (n:Task) WHERE n.status <> 'done' AND {free} "
                            "RETURN n.id AS id, n.redo AS redo", now=self.clock())
            tasks = [t for t in tasks if not self._blocked(t["id"])]
            redo = sorted((t["id"] for t in tasks if t["redo"]), key=id_key)
            if redo and "redo_task" in ok:
                return self._action(agent, redo[0], "Task", lease)

            checks = [] if "verify" not in ok else self._q(
                f"MATCH (n) WHERE ((n:Assumption AND n.status IN ['stale', 'unverified']) "
                f"OR (n:Fact AND n.status = 'stale' AND coalesce(n.stale_from, '') <> 'rework')) AND {free} "
                "RETURN n.id AS id, [l IN labels(n) WHERE l <> 'R'][0] AS label, n.status AS status, "
                "n.stale_from AS stale_from", now=self.clock())
            if checks:
                for c in checks:
                    c["exposure"] = self._exposure(c["id"])
                # Root causes first: a belief whose own source changed, then other stale beliefs,
                # then never-checked assumptions; within each, the one with most riding on it.
                # Re-confirming a root cause clears everything stale above it in one re-check.
                def rank(c):
                    if c["status"] == "stale":
                        return 0 if c["stale_from"] == "source" else 1
                    return 2
                checks.sort(key=lambda c: (rank(c), -c["exposure"], id_key(c["id"])))
                c = checks[0]
                return self._action(agent, c["id"], c["label"], lease, exposure=c["exposure"])

            todo = sorted((t["id"] for t in tasks), key=id_key)
            if todo and "do_task" in ok:
                return self._action(agent, todo[0], "Task", lease)
            idle = {"action": "idle", "agent": agent, "notices": self.notices(agent)}
            waiting = self.questions()
            if waiting:   # nothing to do, but someone has to answer these
                idle["open_questions"] = [{k: q[k] for k in ("id", "text", "blocks")} for q in waiting]
            return idle

    def _action(self, agent: str, node_id: str, label: str, lease: float, **extra: Any) -> dict:
        res = self.claim(agent, node_id, lease)
        node = self.get(node_id)
        if label == "Task":
            action = "redo_task" if node.get("redo") else "do_task"
        else:
            action = "verify"
        return {"action": action, "agent": agent, "id": node_id, "kind": label, "text": node.get("text"),
                "until": res.get("until"), **extra, "context": self._context(node, action),
                "notices": self.notices(agent)}

    def _context(self, node: dict, action: str) -> dict:
        """Everything an agent needs to start on an item without another round trip."""
        nid, label = node["id"], node["label"]
        up_ids, edges = self.upstream([nid])
        up = self._nodes(up_ids)
        sources = sorted({n["ref"] for n in up.values() if n["label"] == "Source" and n.get("kind") in ("file", "url")})
        ctx: dict[str, Any] = {"sources": sources}
        if label in BELIEF:
            direct = {b for a, t, b in edges if a == nid}
            ctx["rests_on"] = [{"id": i, "kind": up[i]["label"], "text": up[i].get("text") or up[i].get("ref"),
                                "status": up[i].get("status") or up[i].get("kind")}
                               for i in sorted(direct, key=id_key) if i in up]
            ctx["assumptions_resting_on_it"] = self._q(
                "MATCH (a:Assumption)-[:SUPPORTED_BY]->(:R {id: $id}) RETURN a.id AS id, a.text AS text, "
                "a.status AS status ORDER BY id", id=nid)
            if node.get("status") == "stale":
                if node.get("stale_from") == "source":
                    ctx["reason"] = f"Its source changed ({', '.join(sorted(r['text'] for r in ctx['rests_on'] if r['kind'] == 'Source')) or 'a source'}) since it was recorded."
                    diff = self._q("MATCH (c:Change)-[:ON]->(:R {id: $id}) WHERE c.excerpt_from IS NOT NULL "
                                   "RETURN c.excerpt_from AS was, c.excerpt_to AS now ORDER BY c.seq DESC LIMIT 1", id=nid)
                    if diff:
                        ctx["changed_text"] = diff[0]
                else:
                    risky = [i for i in direct if i in up and up[i].get("status") in ("stale", "contradicted")]
                    ctx["reason"] = f"Something it rests on changed: {', '.join(sorted(risky, key=id_key)) or 'upstream'}."
            else:
                ctx["reason"] = f"Never checked; {self._exposure(nid)} items depend on it."
        else:
            impl = [b for a, t, b in edges if a == nid and t == "IMPLEMENTS"]
            if impl and impl[0] in up:
                d = up[impl[0]]
                ctx["implements"] = {"id": d["id"], "text": d.get("text"), "status": d.get("status"),
                                     **{k: d[k] for k in ("rationale", "alternatives") if d.get(k)}}
            ctx["depends_on"] = [{"id": b, "text": up[b].get("text")} for a, t, b in edges
                                 if a == nid and t == "DEPENDS_ON" and b in up]
            if action == "redo_task":
                # from the log, so it survives a re-plan that moved the task to a new decision
                cause = next((r["cause"] for r in self._q(
                    "MATCH (c:Change {to: 'reopened'})-[:ON]->(:R {id: $id}) OPTIONAL MATCH (c)-[:CAUSED_BY]->(x) "
                    "RETURN c.seq AS seq, x.id AS cause ORDER BY seq DESC LIMIT 1", id=nid)), None)
                broken = [r["id"] for r in self._q(
                    "MATCH (:Fact {id: $f})-[:CONTRADICTS]->(a:Assumption) RETURN a.id AS id", f=cause)] if cause else []
                moved = self._q("MATCH (c:Change {field: 'implements'})-[:ON]->(:R {id: $id}) "
                                "RETURN c.seq AS seq, c.from AS old ORDER BY seq DESC LIMIT 1", id=nid)
                about = self._nodes([*broken, *(m["old"] for m in moved), *([cause] if cause else [])])
                parts = ["Reopened."]
                for b in sorted(broken, key=id_key):
                    parts.append(f'{b} "{about[b].get("text")}" was contradicted by {cause} '
                                 f'"{about[cause].get("text")}".')
                if moved and moved[0]["old"] in about:
                    old = about[moved[0]["old"]]
                    parts.append(f'This task used to implement {old["id"]} "{old.get("text")}", which '
                                 f'{ctx.get("implements", {}).get("id", "a new decision")} now replaces: '
                                 "redo it for the new decision.")
                ctx["reason"] = " ".join(parts)
                up_ids = set(up_ids) | set(broken) | {m["old"] for m in moved}
                ctx["previous_output"] = [o["text"] for o in self._q(
                    "MATCH (f:Fact)-[:FROM]->(:Source {kind: 'task', ref: $t}) WHERE f.status IN ['stale', 'superseded'] "
                    "RETURN f.id AS id, f.text AS text ORDER BY id", t=nid)]
            else:
                ctx["reason"] = "Ready: everything it depends on is done."
        ctx["notes"] = self._notes([nid, *up_ids])
        return ctx

    def stale(self) -> list[dict]:
        """Stale facts and assumptions to re-check, root causes (own source changed) first,
        then by how much rests on them."""
        with self.store.tx():
            rows = self._q("MATCH (n) WHERE (n:Fact OR n:Assumption) AND n.status = 'stale' "
                           "AND coalesce(n.stale_from, '') <> 'rework' "
                           "OPTIONAL MATCH (n)-[:FROM]->(s:Source) "
                           "RETURN n.id AS id, [l IN labels(n) WHERE l <> 'R'][0] AS kind, n.text AS text, "
                           "n.stale_from AS stale_from, collect(s.ref) AS sources")
            for r in rows:
                r["sources"] = sorted(x for x in r["sources"] if x)
                r["exposure"] = self._exposure(r["id"])
            rows.sort(key=lambda r: (r["stale_from"] != "source", -r["exposure"], id_key(r["id"])))
            return rows

    # ---------------------------------------------------------------- audit
    # Statuses that still need something: a belief that may be used or re-checked, a decision
    # that is in force, a task that is not abandoned. Terminal history (contradicted,
    # superseded, invalid, reopened-and-moved) is not "live".
    _LIVE = {"Fact": {"valid", "unverified", "stale"},
             "Assumption": {"valid", "unverified", "stale"},
             "Decision": {"valid", "at_risk"},
             "Task": {"open", "claimed", "done", "reopened"}}

    def _live_dependents(self, ids: Iterable[str]) -> dict[str, dict]:
        """Transitive dependents that still rely on ``ids`` (terminal history excluded)."""
        return {nid: n for nid, n in self._nodes(self.dependents(ids)).items()
                if n.get("status") in self._LIVE.get(n["label"], set())}

    def audit(self) -> dict:
        """A read-only health report over the whole graph.

        ``plumbline check`` answers "did a source change?". ``audit`` answers "what in this
        memory should not be trusted right now?": stale and contradicted beliefs that still
        have live dependents, invalid decisions that still have live dependents, superseded
        nodes that live work still rests on, tasks at risk or implementing an invalid decision,
        and missing sources. Resolved history (a contradiction that was re-planned, a
        superseded decision nothing points at any more) is reported but does not make the
        store unclean. It never writes, so it is safe on a read-only store.
        """
        with self.store.tx():
            beliefs = self._q(
                "MATCH (n) WHERE (n:Fact OR n:Assumption) AND n.status IN "
                "['stale', 'contradicted', 'superseded'] "
                "RETURN n.id AS id, [l IN labels(n) WHERE l <> 'R'][0] AS label, "
                "n.text AS text, n.status AS status ORDER BY n.id")
            for b in beliefs:
                # A stale belief is a re-check queue item even when nothing depends on it yet:
                # recall can still hand it to an agent. Contradicted and superseded beliefs are
                # terminal; they only matter while live work still rests on them.
                b["resolved"] = b["status"] != "stale" and not self._live_dependents([b["id"]])
            beliefs.sort(key=lambda b: ({'contradicted': 0, 'stale': 1, 'superseded': 2}[b["status"]],
                                         id_key(b["id"])))
            invalid = []
            for d in sorted(self._q("MATCH (d:Decision {status: 'invalid'}) "
                                    "RETURN d.id AS id, d.text AS text"), key=lambda d: id_key(d["id"])):
                if self._live_dependents([d["id"]]):
                    invalid.append(d)
            superseded_rows = []
            for n in sorted(self._q(
                    "MATCH (n) WHERE (n:Fact OR n:Assumption OR n:Decision) AND n.status = 'superseded' "
                    "RETURN n.id AS id, [l IN labels(n) WHERE l <> 'R'][0] AS label, n.text AS text"),
                    key=lambda n: id_key(n["id"])):
                live = [{"id": nid, "label": m["label"]}
                        for nid, m in self._live_dependents([n["id"]]).items()]
                if live:
                    superseded_rows.append({"id": n["id"], "label": n["label"], "text": n["text"],
                                            "live_dependents": sorted(live, key=lambda x: id_key(x["id"]))})
            broken_tasks = self._q(
                "MATCH (t:Task) WHERE t.at_risk = true OR EXISTS { "
                "MATCH (t)-[:IMPLEMENTS]->(d:Decision {status: 'invalid'}) } "
                "RETURN t.id AS id, t.text AS text, t.status AS status, t.at_risk AS at_risk "
                "ORDER BY t.id")
            broken_tasks.sort(key=lambda t: id_key(t["id"]))
            missing = []
            for s in self._q("MATCH (s:Source {kind: 'file'}) RETURN s.id AS id, s.ref AS ref ORDER BY s.id"):
                path = Path(s["ref"])
                if not path.is_absolute():
                    path = self.root / path
                if not path.exists():
                    missing.append({"id": s["id"], "ref": s["ref"]})
            unresolved = [b for b in beliefs if not b["resolved"]]
            counts = {"stale": sum(b["status"] == "stale" for b in unresolved),
                      "contradicted": sum(b["status"] == "contradicted" for b in unresolved),
                      "superseded": sum(b["status"] == "superseded" for b in beliefs),
                      "invalid_decisions": len(invalid),
                      "superseded_live": len(superseded_rows),
                      "broken_tasks": len(broken_tasks),
                      "missing_sources": len(missing)}
            clean = not any(counts[k] for k in ("stale", "contradicted", "invalid_decisions",
                                                "superseded_live", "broken_tasks", "missing_sources"))
            return {"clean": clean, "counts": counts, "beliefs": beliefs,
                    "invalid_decisions": invalid, "superseded_live": superseded_rows,
                    "broken_tasks": broken_tasks, "missing_sources": missing}

    # ---------------------------------------------------------------- summary
    def status(self) -> dict:
        rows = self._q("MATCH (n:R) WHERE n.status IS NOT NULL RETURN [l IN labels(n) WHERE l <> 'R'][0] AS label, "
                       "n.status AS status, count(*) AS c")
        out: dict[str, dict[str, int]] = {}
        for r in rows:
            out.setdefault(r["label"], {})[r["status"]] = r["c"]
        at_risk = self._q("MATCH (t:Task) WHERE t.at_risk = true RETURN t.id AS id")
        return {"counts": out, "tasks_at_risk": sorted((r["id"] for r in at_risk), key=id_key)}
