"""API diff between two versions of a library, read from the wheels with ``ast`` (nothing is imported).

    python demo/langgraph_upgrade/apidiff.py <old dir> <new dir> [--app demo/langgraph_upgrade/app]

Each directory is an unpacked set of wheels. The diff lists symbols that were removed or moved, parameters
that were removed, added without a default or renamed, and things that now warn about deprecation.
``affected`` then looks for those symbols in an application's own code.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

PKG = "langgraph"


@dataclass
class Change:
    kind: str        # removed | moved | module-removed | param-removed | param-required | deprecated
    module: str
    name: str        # symbol, or Class.method
    detail: str
    hits: list[str] = field(default_factory=list)   # filled by affected()

    def as_dict(self) -> dict:
        return {"kind": self.kind, "module": self.module, "name": self.name, "detail": self.detail, "hits": self.hits}


def _public(parts: list[str]) -> bool:
    return not any(p.startswith("_") and p != "__init__" for p in parts)


def _params(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[dict[str, bool], bool]:
    """Parameter name -> has a default. Second value: accepts **kwargs."""
    a, out = fn.args, {}
    pos = a.posonlyargs + a.args
    for i, x in enumerate(pos):
        out[x.arg] = i >= len(pos) - len(a.defaults)
    for x, d in zip(a.kwonlyargs, a.kw_defaults):
        out[x.arg] = d is not None
    out.pop("self", None)
    out.pop("cls", None)
    return out, a.kwarg is not None


def _deprecation_messages(node: ast.AST) -> list[str]:
    msgs = []
    for d in getattr(node, "decorator_list", []):
        if isinstance(d, ast.Call) and "deprecated" in ast.unparse(d.func).lower() and d.args:
            if isinstance(d.args[0], ast.Constant) and isinstance(d.args[0].value, str):
                msgs.append(d.args[0].value)
        elif "deprecated" in ast.unparse(d).lower():
            msgs.append("deprecated")
    for n in ast.walk(node):
        if isinstance(n, ast.Call) and "warn" in ast.unparse(n.func).lower() and n.args:
            first = n.args[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str) and "deprecat" in first.value.lower():
                msgs.append(first.value)
    return msgs


class Surface:
    """What a package exposes: ``defs[(module, name)]``, importable names per module, and warnings."""

    def __init__(self, root: Path) -> None:
        self.defs: dict[tuple[str, str], dict] = {}
        self.names: dict[str, set[str]] = {}     # importable from the module: defined or re-exported
        self.defined: dict[str, set[str]] = {}   # defined in the module itself
        for f in sorted((root / PKG).rglob("*.py")):
            rel = f.relative_to(root).with_suffix("").parts
            if not _public(list(rel)):
                continue
            module = ".".join(rel[:-1] if rel[-1] == "__init__" else rel)
            try:
                tree = ast.parse(f.read_text(errors="ignore"))
            except SyntaxError:
                continue
            self.names.setdefault(module, set())
            self.defined.setdefault(module, set())
            for node in tree.body:
                self._top(module, node)

    def _top(self, module: str, node: ast.stmt) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            params, kw = _params(node)
            self.defs[(module, node.name)] = {"params": params, "kwargs": kw, "warns": _deprecation_messages(node)}
            self.names[module].add(node.name)
            self.defined[module].add(node.name)
        elif isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            self.names[module].add(node.name)
            self.defined[module].add(node.name)
            self.defs[(module, node.name)] = {"params": {}, "kwargs": True, "warns": _deprecation_messages(node)}
            for m in node.body:
                if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                        not m.name.startswith("_") or m.name == "__init__"):
                    params, kw = _params(m)
                    key = node.name if m.name == "__init__" else f"{node.name}.{m.name}"
                    d = self.defs.setdefault((module, key), {"params": {}, "kwargs": True, "warns": []})
                    d.update(params=params, kwargs=kw)
                    d["warns"] = d["warns"] + _deprecation_messages(m)
        elif isinstance(node, ast.ImportFrom) and (node.level or (node.module or "").startswith(PKG)):
            for a in node.names:
                if a.name != "*" and not (a.asname or a.name).startswith("_"):
                    self.names[module].add(a.asname or a.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and not t.id.startswith("_"):
                    self.names[module].add(t.id)


def diff(old: Path, new: Path) -> list[Change]:
    a, b = Surface(old), Surface(new)
    where_new: dict[str, list[str]] = {}
    for m, names in b.defined.items():
        for n in names:
            where_new.setdefault(n, []).append(m)
    out: list[Change] = []
    for m in sorted(a.names):
        if m not in b.names:
            if a.defined[m]:
                out.append(Change("module-removed", m, m, f"module {m} no longer exists"))
            continue
        for n in sorted(a.names[m] - b.names[m]):
            if n.isupper():
                continue
            moved = [x for x in where_new.get(n, []) if x != m]
            if moved:
                out.append(Change("moved", m, n, f"now in {moved[0]}"))
            else:
                out.append(Change("removed", m, n, f"{n} is gone from {m}"))
    for (m, n), od in sorted(a.defs.items()):
        nd = b.defs.get((m, n))
        if nd is None:
            continue
        for p in sorted(set(od["params"]) - set(nd["params"])):
            if not nd["kwargs"]:
                out.append(Change("param-removed", m, n, f"parameter `{p}` was removed"))
        for p in sorted(set(nd["params"]) - set(od["params"])):
            if not nd["params"][p]:
                out.append(Change("param-required", m, n, f"new required parameter `{p}`"))
        for msg in nd["warns"]:
            if msg not in od["warns"]:
                out.append(Change("deprecated", m, n, re.sub(r"\s+", " ", msg)[:200]))
    for (m, n), nd in sorted(b.defs.items()):
        if (m, n) not in a.defs:
            for msg in nd["warns"]:
                out.append(Change("deprecated", m, n, re.sub(r"\s+", " ", msg)[:200]))
    seen, uniq = set(), []
    for c in out:
        params = tuple(sorted(re.findall(r"`(\w+)`", c.detail)[:1])) or c.detail[:40].lower()
        key = (c.kind, c.module, c.name, params)
        if key not in seen:
            seen.add(key)
            uniq.append(c)
    return uniq


def affected(changes: list[Change], app: Path) -> list[Change]:
    """Mark each change with the app locations that use the symbol. Returns only the changes that hit."""
    imports: dict[str, list[str]] = {}   # imported name -> "file:line"
    calls: dict[str, list[str]] = {}     # attribute or function called -> locations
    kwargs: dict[str, list[str]] = {}    # keyword used in a call -> locations
    for f in sorted(app.rglob("*.py")):
        tree = ast.parse(f.read_text())
        for n in ast.walk(tree):
            loc = f"{f.name}:{getattr(n, 'lineno', 0)}"
            if isinstance(n, ast.ImportFrom) and (n.module or "").startswith(PKG):
                for a in n.names:
                    imports.setdefault(a.name, []).append(f"{loc} from {n.module} import {a.name}")
            elif isinstance(n, ast.Call):
                fn = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", None)
                if fn:
                    calls.setdefault(fn, []).append(loc)
                    for k in n.keywords:
                        if k.arg:
                            kwargs.setdefault((fn, k.arg), []).append(f"{loc} {fn}({k.arg}=...)")
    hit = []
    for c in changes:
        sym = c.name.split(".")[-1]
        if c.kind in ("removed", "moved", "module-removed"):
            c.hits = imports.get(sym, [])
        elif c.kind == "deprecated" and "." not in c.name and not re.findall(r"`(\w+)` is deprecated", c.detail):
            c.hits = imports.get(sym, [])
        if c.kind in ("param-removed", "param-required", "deprecated"):
            params = [p for p in re.findall(r"`(\w+)`", c.detail)[:1] if p != sym]
            for p in params:
                c.hits += kwargs.get((sym, p), [])
            if not params and "." in c.name:
                c.hits += [h for h in calls.get(sym, [])]
        c.hits = sorted(set(c.hits))
        if c.hits and not any(h.name.split(".")[-1] == sym and h.hits == c.hits and h.kind == c.kind for h in hit):
            hit.append(c)
    return hit


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("old")
    ap.add_argument("new")
    ap.add_argument("--app")
    a = ap.parse_args()
    ch = diff(Path(a.old), Path(a.new))
    kinds: dict[str, int] = {}
    for c in ch:
        kinds[c.kind] = kinds.get(c.kind, 0) + 1
    print(len(ch), "changes", kinds)
    for c in (affected(ch, Path(a.app)) if a.app else ch[:40]):
        print(f"{c.kind:<15} {c.module}.{c.name}: {c.detail}", *c.hits[:3], sep="\n    " if c.hits else "")
