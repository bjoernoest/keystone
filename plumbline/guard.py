"""The edit guard: which files must not be edited until a belief is re-checked.

Files are tied to memory with ``affects`` (on ``assume``, ``decide``, ``add_task``, or later with
``Plumbline.affects``). An edit to such a file is blocked while something it depends on is weak:

* a belief is **stale**: verify it;
* a decision is **invalid**: replace it;
* an assumption nobody verified has **no evidence left, lost evidence, or only copies of one source**
  (needs the ``keystone`` package): verify it, or support it with an independent source.

Files that depend on nothing weak, and files nobody declared, are never blocked. An assumption with one
honest source ("thin") is not blocked either: for code, the file itself is the authority.

Only one process may open a store, and that is usually the MCP server. So the owner of the store writes
the verdict to ``<store>.guard.json`` and the Claude Code hook (skill/hooks/pre-edit.py) reads that file.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable

if TYPE_CHECKING:
    from .core import Plumbline

BLOCKING = {"unsupported": "has no surviving evidence", "eroded": "has lost part of its evidence",
            "echo": "has several citations that all come from one origin"}
_BELIEF = ("Fact", "Assumption")


def clean_patterns(patterns: Iterable[str]) -> list[str]:
    """Validated project-relative patterns: ``src/auth.py``, ``src/*.py``, ``src/auth/`` or ``src/**/x.py``."""
    if isinstance(patterns, str):
        patterns = [patterns]
    out = []
    for p in patterns:
        p = re.sub(r"^(\./)+", "", str(p).strip().replace("\\", "/"))
        if not p or p.startswith("/") or re.match(r"[A-Za-z]:", p) or ".." in p.split("/"):
            raise ValueError(f"affects takes paths inside the project, relative to its root; got {p!r}")
        if p not in out:
            out.append(p)
    return out


def guard_path(store_path: str) -> Path:
    return Path(store_path + ".guard.json")


def _weak(rx: "Plumbline") -> dict[str, str]:
    """Keystone's verdict per assumption; empty when Keystone is not installed."""
    try:
        from keystone.bridge import weak_support
    except ImportError:
        return {}
    return {s.node: s.severity for s in weak_support(rx.store) if s.label == "Assumption" and s.severity in BLOCKING}


def blocks(rx: "Plumbline") -> list[dict[str, Any]]:
    """One entry per guarded node that depends on something weak: its files and what to do first."""
    from .core import DEP, id_key

    with rx.store.tx():
        nodes = {r["id"]: {"label": r["label"], **r["p"]} for r in rx.store.q(
            "MATCH (n:R) WHERE n:Fact OR n:Assumption OR n:Decision OR n:Task "
            "RETURN n.id AS id, [l IN labels(n) WHERE l <> 'R'][0] AS label, properties(n) AS p")}
        guarded = sorted((i for i, n in nodes.items() if n.get("affects") and n.get("status") != "superseded"),
                         key=id_key)
        if not guarded:
            return []
        ups: dict[str, list[str]] = {}
        for r in rx.store.q(f"MATCH (a:R)-[:{DEP}]->(b:R) RETURN a.id AS a, b.id AS b"):
            ups.setdefault(r["a"], []).append(r["b"])
        refs: dict[str, list[str]] = {}
        for r in rx.store.q("MATCH (f:Fact)-[:FROM]->(s:Source) WHERE s.kind IN ['file', 'url'] "
                            "RETURN f.id AS f, s.ref AS ref"):
            refs.setdefault(r["f"], []).append(r["ref"])
        weak: dict[str, str] | None = None

        def cause(i: str) -> dict[str, Any]:
            n, seen, todo = nodes[i], {i}, [i]
            while todo:  # sources to re-read: everything below the belief
                for u in ups.get(todo.pop(), []):
                    if u not in seen:
                        seen.add(u)
                        todo.append(u)
            return {"id": i, "kind": n["label"], "text": n.get("text", ""),
                    "sources": sorted({ref for s in seen for ref in refs.get(s, [])})}

        out = []
        for g in guarded:
            found: dict[str, dict] = {}
            seen, todo = {g}, [g]
            while todo:
                i = todo.pop()
                n = nodes.get(i)
                if n is None:
                    continue
                status, below = n.get("status"), ups.get(i, [])
                if n["label"] in _BELIEF:
                    if status == "stale":
                        # verifying the fact whose source changed also restores what rests on it
                        below = [u for u in below if nodes.get(u, {}).get("status") == "stale"]
                        if not below:
                            found[i] = {**cause(i), "why": "is stale: what it rests on changed", "do": "verify"}
                    elif status == "unverified" and n["label"] == "Assumption":
                        below = []
                        weak = _weak(rx) if weak is None else weak
                        if i in weak:
                            found[i] = {**cause(i), "why": BLOCKING[weak[i]], "do": "verify"}
                    else:
                        below = []  # verified, or known to be wrong: settled, nothing left to check
                elif n["label"] == "Decision" and status == "invalid":
                    below = []
                    found[i] = {**cause(i), "why": "is invalid: something it rests on proved wrong", "do": "replan"}
                for u in below:
                    if u not in seen:
                        seen.add(u)
                        todo.append(u)
            if found:
                n = nodes[g]
                out.append({"files": list(n["affects"]), "node": g, "kind": n["label"], "text": n.get("text", ""),
                            "causes": [found[i] for i in sorted(found, key=id_key)]})
        return out


def write(rx: "Plumbline") -> Path | None:
    """Bring ``<store>.guard.json`` up to date. Projects that declare no files never get one."""
    if rx.store.path == ":memory:" or rx.store.read_only:
        return None
    path = guard_path(rx.store.path)
    with rx.store.tx():  # held while writing, so an older verdict cannot overwrite a newer one
        if not path.exists() and not rx.store.q(
                "MATCH (n:R) WHERE n.affects IS NOT NULL RETURN n.id AS id LIMIT 1"):
            return None
        data = json.dumps({"version": 1, "root": os.path.relpath(rx.root, path.resolve().parent).replace(os.sep, "/"),
                           "blocks": blocks(rx)}, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
        if not path.exists() or path.read_text(encoding="utf-8") != data:
            tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
            tmp.write_text(data, encoding="utf-8")
            os.replace(tmp, path)
    return path


def refresh(rx: "Plumbline") -> None:
    """``write`` for servers and commands: a problem here must not fail the operation that came first."""
    try:
        write(rx)
    except Exception as e:  # noqa: BLE001
        print(f"plumbline: could not update the edit guard: {e}", file=sys.stderr)
