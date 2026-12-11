"""A LangGraph ``BaseStore`` backed by Plumbline.

Use it wherever LangGraph takes a store::

    from plumbline.langgraph_store import PlumblineStore

    store = PlumblineStore(".plumbline/memory.rl")
    graph = builder.compile(store=store)

    store.put(("atlas", "facts"), "dbx-license",
              {"text": "DBX is Apache-2.0", "sources": ["file:docs/dbx/LICENSE.md"]})
    store.check()                                   # re-hash sources; dependents go stale
    item = store.get(("atlas", "facts"), "dbx-license")
    item.value["_plumbline"]["status"]              # "valid", later "stale"

Every item is a Plumbline *fact*. Staleness needs to know where a fact came from, so
a value may carry a ``sources`` list of strings:

    ``"file:path"``  a file, hashed (path is relative to the store's root)
    ``"url:https://…"``  a page, hashed
    ``"user:…"``  something the user said (never goes stale on its own)
    ``"fact:f-3"``  derived from another fact (the id Plumbline gave it)

An item without hashed sources is stored as ``unverified`` and can never be flagged as stale.

What differs from other stores:

* ``get`` and ``search`` return a copy of the value with an extra ``_plumbline`` entry:
  ``{"id", "status", "warning"?}``. It is never written back, so a round trip does not change the value.
* Staleness is detected by :meth:`PlumblineStore.check` (or ``check_on_read=True``), not by a read.
* Overwriting a key with a different text or sources marks the old fact as contradicted, and deleting
  a key erases the fact (``Plumbline.forget``). Either way everything that rested on it is flagged.
  Overwriting with the same text and sources only updates the other fields.
* ``search`` with a ``query`` is keyword (BM25) search over the item text; there is no semantic
  (embedding) search, and ``index`` and ``ttl`` arguments are ignored.
"""
from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

try:
    from langgraph.store.base import (
        BaseStore, GetOp, Item, ListNamespacesOp, Op, PutOp, Result, SearchItem, SearchOp,
    )
except ImportError as e:  # pragma: no cover - exercised only without the extra
    raise ImportError("PlumblineStore needs LangGraph: pip install 'plumbline[langgraph]'") from e

from . import sources as src
from .core import Plumbline, PlumblineError

_KINDS = {"file": src.file, "url": src.url, "user": src.user}


def _parse_sources(entries: Any) -> tuple[list[src.SourceSpec], list[str]]:
    """``["file:a.md", "fact:f-1"]`` -> (source specs, ids of facts it derives from)."""
    if entries is None:
        return [], []
    if isinstance(entries, str) or not isinstance(entries, Iterable):
        raise ValueError("'sources' must be a list of strings like 'file:docs/a.md'")
    specs: list[src.SourceSpec] = []
    derived: list[str] = []
    for e in entries:
        kind, sep, ref = e.partition(":") if isinstance(e, str) else ("", "", "")
        if not sep or not ref:
            raise ValueError(f"bad source {e!r}: expected 'file:…', 'url:…', 'user:…' or 'fact:<id>'")
        if kind == "fact":
            derived.append(ref)
        elif kind in _KINDS:
            specs.append(_KINDS[kind](ref))
        else:
            raise ValueError(f"bad source {e!r}: unknown kind {kind!r}")
    return specs, derived


def _text_of(value: dict[str, Any]) -> str:
    text = value.get("text")
    if isinstance(text, str) and text.strip():
        return text
    # ``_plumbline`` is metadata a get() added to a copy of the value; a round trip must not change the text
    body = {k: v for k, v in value.items() if k not in ("sources", "_plumbline")}
    return json.dumps(body, sort_keys=True, ensure_ascii=False, default=str)


def _when(ts: float | None) -> datetime:
    return datetime.fromtimestamp(ts or 0.0, tz=timezone.utc)


def _matches(value: dict[str, Any], flt: dict[str, Any] | None) -> bool:
    """LangGraph filter semantics: exact match per key, or operators $eq $ne $gt $gte $lt $lte."""
    for key, want in (flt or {}).items():
        have = value.get(key)
        if isinstance(want, dict) and want and all(k.startswith("$") for k in want):
            try:
                ok = all({"$eq": lambda: have == v, "$ne": lambda: have != v, "$gt": lambda: have > v,
                          "$gte": lambda: have >= v, "$lt": lambda: have < v, "$lte": lambda: have <= v}[op]()
                         for op, v in want.items())
            except (KeyError, TypeError):
                ok = False
        else:
            ok = have == want
        if not ok:
            return False
    return True


class PlumblineStore(BaseStore):
    """LangGraph store whose items are Plumbline facts. See the module docstring."""

    supports_ttl = False

    def __init__(self, store: Plumbline | str = ":memory:", *, root: str | None = None,
                 check_on_read: bool = False):
        """``store``: an open :class:`Plumbline`, or a path to a ``.rl`` file (opened, and closed by
        :meth:`close`). ``root``: directory that ``file:`` sources resolve against.
        ``check_on_read``: run :meth:`check` before every ``get``/``search`` batch (re-hashes every
        source, so it costs a network round trip per ``url:`` source)."""
        self.rx = store if isinstance(store, Plumbline) else Plumbline(store, root=root)
        self._owns = not isinstance(store, Plumbline)
        self.check_on_read = check_on_read

    def close(self) -> None:
        if self._owns:
            self.rx.close()

    # ------------------------------------------------------------------ Plumbline extras
    def check(self) -> dict:
        """Re-hash every source; facts resting on a changed source go stale. Same as ``Plumbline.check``."""
        return self.rx.check()

    def stale(self) -> list[dict]:
        """Stale items to re-check, root causes first: ``{namespace, key, id, text, sources, …}``."""
        out = []
        for s in self.rx.stale():
            row = self._row_by_id(s["id"])
            if row:
                out.append({"namespace": tuple(json.loads(row["ns"])), "key": row["key"], **s})
        return out

    def why(self, namespace: tuple[str, ...], key: str) -> dict:
        """What the item rests on and how it changed; ``Plumbline.why`` on its fact."""
        row = self._row(namespace, key)
        if not row:
            raise KeyError(f"no item {namespace!r}/{key!r}")
        return self.rx.why(row["id"])

    def verify(self, namespace: tuple[str, ...], key: str, still_true: bool, note: str = "") -> dict:
        """Record the result of re-checking an item: ``Plumbline.verify`` on its fact."""
        row = self._row(namespace, key)
        if not row:
            raise KeyError(f"no item {namespace!r}/{key!r}")
        return self.rx.verify(row["id"], still_true, note)

    # ------------------------------------------------------------------ rows
    _COLS = ("n.id AS id, n.sw_ns AS ns, n.sw_key AS key, n.sw_value AS value, "
             "n.created_at AS created, n.sw_updated AS updated, n.status AS status")

    def _row(self, namespace: tuple[str, ...], key: str) -> dict | None:
        rows = self.rx._q(f"MATCH (n:Fact) WHERE n.sw_ns = $ns AND n.sw_key = $k RETURN {self._COLS}",
                          ns=json.dumps(list(namespace)), k=key)
        return rows[0] if rows else None

    def _row_by_id(self, node_id: str) -> dict | None:
        rows = self.rx._q(f"MATCH (n:Fact {{id: $id}}) WHERE n.sw_key IS NOT NULL RETURN {self._COLS}", id=node_id)
        return rows[0] if rows else None

    def _all_rows(self) -> list[dict]:
        return self.rx._q(f"MATCH (n:Fact) WHERE n.sw_key IS NOT NULL RETURN {self._COLS} ORDER BY n.created_at, n.id")

    def _item(self, row: dict, score: float | None = None, warning: str | None = None) -> Item:
        value = json.loads(row["value"])
        meta = {"id": row["id"], "status": row["status"]}
        warn = warning or Plumbline._WARN.get(row["status"])
        if warn:
            meta["warning"] = warn
        value["_plumbline"] = meta
        kw = dict(namespace=tuple(json.loads(row["ns"])), key=row["key"], value=value,
                  created_at=_when(row["created"]), updated_at=_when(row["updated"]))
        return Item(**kw) if score is None else SearchItem(**kw, score=score)

    # ------------------------------------------------------------------ operations
    def _get(self, op: GetOp) -> Item | None:
        row = self._row(op.namespace, op.key)
        return self._item(row) if row else None

    def _put(self, op: PutOp) -> None:
        ns, now = json.dumps(list(op.namespace)), self.rx.clock()
        with self.rx.store.tx():
            old = self._row(op.namespace, op.key)
            if op.value is None:                       # delete: erase it; what rested on it is flagged
                if old:
                    self.rx.forget(old["id"])
                return
            value = dict(op.value)
            try:
                blob = json.dumps(value, ensure_ascii=False, sort_keys=True)
            except TypeError as e:
                raise ValueError(f"item value must be JSON-serializable: {e}") from e
            text = _text_of(value)
            specs, derived = _parse_sources(value.get("sources"))
            if old:
                same = (self.rx.get(old["id"])["text"] == text
                        and self.rx._fact_refs(old["id"]) == sorted({(s.kind, s.ref) for s in specs} |
                                                                    {("fact", d) for d in derived}))
                if same:
                    self.rx._q("MATCH (n:Fact {id: $id}) SET n.sw_value = $v, n.sw_updated = $t",
                               id=old["id"], v=blob, t=now)
                    return
                self.rx.verify(old["id"], False, "overwritten in the LangGraph store")
                self.rx._q("MATCH (n:Fact {id: $id}) SET n.sw_key = null, n.sw_ns = null", id=old["id"])
            fid = self.rx.remember(text, [*specs, *derived], dedupe=False)   # one fact per key
            self.rx._q("MATCH (n:Fact {id: $id}) SET n.sw_ns = $ns, n.sw_key = $k, n.sw_value = $v, "
                       "n.sw_updated = $t", id=fid, ns=ns, k=op.key, v=blob, t=now)

    def _namespace_rows(self, prefix: tuple[str, ...]) -> list[dict]:
        """Rows in ``prefix``, filtered in the store instead of by loading every fact.

        Namespaces are stored as JSON arrays; a tuple prefix is the JSON encoding without its
        closing bracket, so ``("a",)`` matches ``["a", "x"]`` but not ``["ab"]``.
        """
        ns_prefix = json.dumps(list(prefix))[:-1]
        return self.rx._q(
            f"MATCH (n:Fact) WHERE n.sw_key IS NOT NULL AND n.sw_ns STARTS WITH $p "
            f"RETURN {self._COLS} ORDER BY n.created_at, n.id", p=ns_prefix)

    def _search(self, op: SearchOp) -> list[SearchItem]:
        prefix = tuple(op.namespace_prefix)
        scores: dict[str, float] = {}
        if op.query:
            terms = " ".join(re.findall(r"\w+", op.query))
            if not terms:
                return []
            # Search inside the namespace only. A global top-N followed by a namespace filter
            # can miss a namespace's best match when other namespaces dominate the ranking.
            ns_prefix = json.dumps(list(prefix))[:-1]
            count = self.rx._q(
                "MATCH (n:Fact) WHERE n.sw_key IS NOT NULL AND n.sw_ns STARTS WITH $p "
                "RETURN count(n) AS c", p=ns_prefix)[0]["c"]
            rows = self.rx._q(
                f"MATCH (n:Fact) WHERE n.sw_key IS NOT NULL AND n.sw_ns STARTS WITH $p "
                f"SEARCH n IN (FULLTEXT INDEX fact_text FOR $q LIMIT $k) SCORE AS score "
                f"RETURN {self._COLS}, score AS score ORDER BY score DESC", p=ns_prefix, q=terms, k=count)
            scores = {r["id"]: r["score"] for r in rows}
        else:
            rows = self._namespace_rows(prefix)
        items = [(r, self._item(r, score=scores.get(r["id"]))) for r in rows]
        items = [it for r, it in items if _matches({k: v for k, v in it.value.items() if k != "_plumbline"}, op.filter)]
        return items[op.offset: op.offset + op.limit]

    def _list_namespaces(self, op: ListNamespacesOp) -> list[tuple[str, ...]]:
        spaces = {tuple(json.loads(r["ns"])) for r in self._all_rows()}
        for cond in op.match_conditions or ():
            path = tuple(cond.path)
            if cond.match_type == "prefix":
                spaces = {n for n in spaces if self._ns_match(n[:len(path)], path)}
            elif cond.match_type == "suffix":
                spaces = {n for n in spaces if self._ns_match(n[len(n) - len(path):] if len(path) <= len(n) else (), path)}
        if op.max_depth is not None:
            spaces = {n[:op.max_depth] for n in spaces}
        ordered = sorted(spaces)
        return ordered[op.offset: op.offset + op.limit]

    @staticmethod
    def _ns_match(have: tuple[str, ...], want: tuple[str, ...]) -> bool:
        return len(have) == len(want) and all(w == "*" or h == w for h, w in zip(have, want))

    # ------------------------------------------------------------------ BaseStore
    def batch(self, ops: Iterable[Op]) -> list[Result]:
        ops = list(ops)
        if self.check_on_read and any(isinstance(o, (GetOp, SearchOp)) for o in ops):
            self.rx.check()
        out: list[Result] = []
        for op in ops:
            if isinstance(op, GetOp):
                out.append(self._get(op))
            elif isinstance(op, SearchOp):
                out.append(self._search(op))
            elif isinstance(op, PutOp):
                try:
                    self._put(op)
                except PlumblineError as e:
                    raise ValueError(str(e)) from e
                out.append(None)
            elif isinstance(op, ListNamespacesOp):
                out.append(self._list_namespaces(op))
            else:  # pragma: no cover
                raise ValueError(f"unknown operation: {op!r}")
        return out

    async def abatch(self, ops: Iterable[Op]) -> list[Result]:
        return await asyncio.to_thread(self.batch, list(ops))
