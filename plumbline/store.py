"""Thin wrapper around a Relate single-file store.

The Store is the only object that talks to Relate. Every public Plumbline operation
runs inside ``Store.tx()``, which holds a process-wide re-entrant lock and one
explicit Relate transaction. Since only one process may open a ``.rl`` file for
writing (spike, Nov 26), the lock makes every operation serialisable.
"""
from __future__ import annotations

import atexit
import hashlib
import json
import threading
import queue
from contextlib import contextmanager
from typing import Any, Iterator

import relate

LABELS = ("Source", "Fact", "Assumption", "Decision", "Task", "Agent", "Change", "Question", "Handoff")
TEXT_LABELS = ("Fact", "Assumption", "Decision", "Task", "Note", "Question", "Handoff")


def _plain(value: Any) -> Any:
    """Convert Relate values into JSON-friendly Python values."""
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


class Store:
    """Owns one Relate connection on a dedicated worker thread.

    Relate connections are thread-affine, so every native call is executed on
    ``_worker``. Callers serialise on ``lock`` (held for a whole transaction),
    which keeps statements of different callers from interleaving.
    """

    def __init__(self, path: str = ":memory:", read_only: bool = False):
        self.path = path
        self.read_only = read_only
        self.lock = threading.RLock()
        self._depth = 0
        # A plain daemon thread (not ThreadPoolExecutor, which refuses work once
        # interpreter shutdown starts) so close() still works from atexit.
        self._jobs: queue.Queue = queue.Queue()
        self._worker_thread = threading.Thread(target=self._serve, name="relate-store", daemon=True)
        self._worker_thread.start()
        self.conn = self._run(lambda: relate.connect(path, read_only=read_only))
        self._closed = False
        atexit.register(self.close)  # never leave the native handle to interpreter teardown
        if not read_only:
            self._ensure_schema()

    def _serve(self) -> None:
        while True:
            job = self._jobs.get()
            if job is None:
                return
            fn, box, done = job
            try:
                box.append((True, fn()))
            except BaseException as e:  # handed back to the caller
                box.append((False, e))
            done.set()

    def _run(self, fn):
        if threading.current_thread() is self._worker_thread:
            return fn()
        box: list = []
        done = threading.Event()
        self._jobs.put((fn, box, done))
        done.wait()
        ok, value = box[0]
        if ok:
            return value
        raise value

    # -- low level ---------------------------------------------------------
    def q(self, stmt: str, **params: Any) -> list[dict]:
        with self.lock:
            return self._run(
                lambda: [_plain(dict(r)) for r in self.conn.execute(stmt, params).fetchall()]
            )

    def _set_autocommit(self, value: bool) -> None:
        self.conn.autocommit = value

    @contextmanager
    def tx(self) -> Iterator["Store"]:
        """One explicit transaction per outermost call; nested calls join it."""
        with self.lock:
            outer = self._depth == 0
            if outer:
                self._run(lambda: self._set_autocommit(False))
            self._depth += 1
            try:
                yield self
            except BaseException:
                self._depth -= 1
                if outer:
                    self._run(self.conn.rollback)
                    self._run(lambda: self._set_autocommit(True))
                raise
            else:
                self._depth -= 1
                if outer:
                    self._run(self.conn.commit)
                    self._run(lambda: self._set_autocommit(True))

    def read_query(self, stmt: str, **params: Any) -> list[dict]:
        """Run a statement in a transaction that is always rolled back, so it cannot write."""

        class _Rollback(Exception):
            pass

        rows: list[dict] = []
        try:
            with self.tx():
                rows = self.q(stmt, **params)
                raise _Rollback
        except _Rollback:
            pass
        return rows

    def close(self) -> None:
        with self.lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._run(self.conn.close)
            finally:
                self._jobs.put(None)
                self._worker_thread.join(timeout=5)
        atexit.unregister(self.close)

    # -- schema ------------------------------------------------------------
    def _ensure_schema(self) -> None:
        existing = {r.get("name") for r in self.q("SHOW CONSTRAINTS YIELD name RETURN name")}
        if "r_id" not in existing:
            # Every Plumbline node carries label :R, so lookups by id are indexed for all kinds.
            self.q("CREATE CONSTRAINT r_id IF NOT EXISTS FOR (n:R) REQUIRE n.id IS UNIQUE")
        indexes = {r.get("name") for r in self.q("SHOW INDEXES YIELD name RETURN name")}
        for label in TEXT_LABELS:
            name = f"{label.lower()}_text"
            if name not in indexes:
                self.q(f"CREATE FULLTEXT INDEX {name} IF NOT EXISTS FOR (n:{label}) ON EACH [n.text]")
        self.q("MERGE (m:Meta {id: 'meta'}) ON CREATE SET m.seq = 0, m.schema = 1")

    def next_id(self, prefix: str) -> str:
        with self.tx():
            row = self.q("MATCH (m:Meta {id:'meta'}) SET m.seq = m.seq + 1 RETURN m.seq AS n")[0]
        return f"{prefix}-{row['n']}"

    # -- inspection ----------------------------------------------------------
    def node_label(self, node_id: str) -> str | None:
        rows = self.q("MATCH (n:R {id: $id}) RETURN labels(n) AS l", id=node_id)
        if not rows:
            return None
        return next(l for l in rows[0]["l"] if l in LABELS)

    def export(self) -> dict:
        nodes = self.q(
            "MATCH (n:R) RETURN [l IN labels(n) WHERE l <> 'R'][0] AS label, properties(n) AS props"
        )
        edges = self.q(
            "MATCH (a:R)-[r]->(b:R) RETURN a.id AS src, type(r) AS type, b.id AS dst, properties(r) AS props"
        )
        nodes.sort(key=lambda n: n["props"]["id"])
        edges.sort(key=lambda e: (e["src"], e["type"], e["dst"]))
        return {"nodes": nodes, "edges": edges}

    def fingerprint(self) -> str:
        blob = json.dumps(self.export(), sort_keys=True, default=str)
        return hashlib.sha256(blob.encode()).hexdigest()
