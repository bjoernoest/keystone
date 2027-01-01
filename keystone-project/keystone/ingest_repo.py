"""Build a blast-radius graph from a real Python repository.

Static only: functions, calls resolved through imports, tests, entry points (console scripts,
``__main__`` guards, web routes) and the pip packages each function uses, with the
installed versions and their own requirements. Calls Keystone cannot resolve (``getattr``,
``eval``, ``importlib.import_module``...) become Unknown nodes so they are reported rather
than hidden. Runtime-observed edges come from :mod:`keystone.runtime`.
"""
from __future__ import annotations

import ast
import re
import sys
import tomllib
from importlib import metadata
from pathlib import Path

from .code_index import CodeIndex
from .graph import EvidenceGraph

SKIP_DIRS = {".git", ".venv", "venv", "env", "node_modules", "__pycache__", "build", "dist",
             "site-packages", ".tox", ".mypy_cache", ".pytest_cache"}
DYNAMIC = {"getattr", "eval", "exec", "__import__", "import_module"}
ROUTE_VERBS = {"get", "post", "put", "delete", "patch", "route", "head", "options"}


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _py_files(root: Path):
    for p in sorted(root.rglob("*.py")):
        rel = p.relative_to(root)
        if not any(part in SKIP_DIRS or part.endswith(".egg-info") for part in rel.parts):
            yield p, rel


def _module_name(path: Path, root: Path) -> str:
    """Dotted import name: the package chain above the file, so ``a/b/c.py`` is ``b.c`` when only ``b`` has an ``__init__``."""
    parts = [] if path.stem == "__init__" else [path.stem]
    d = path.parent
    while d != root.parent and (d / "__init__.py").exists():
        parts.insert(0, d.name)
        d = d.parent
    return ".".join(parts) or path.parent.name


def _is_test(rel: Path, name: str) -> bool:
    in_tests = "tests" in rel.parts or "test" in rel.parts or rel.name.startswith("test_")
    return in_tests and name.startswith("test")


class _Scan(ast.NodeVisitor):
    """Collects the functions of one module with their calls and the external names they touch."""

    def __init__(self, module: str, internal: set[str]):
        self.module, self.internal = module, internal
        self.alias: dict[str, str] = {}      # local name -> dotted target
        self.funcs: dict[str, dict] = {}     # qualified name -> info
        self.main_calls: list[ast.Call] = []
        self.module_info = {"calls": [], "names": set(), "dynamic": []}
        self._stack: list[dict] = []
        self._classes: list[str] = []

    def visit_Import(self, node: ast.Import) -> None:
        for a in node.names:
            self.alias[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        base = node.module or ""
        if node.level:
            parts = self.module.split(".")
            parts = parts[: max(0, len(parts) - node.level)] if self.module else []
            base = ".".join(parts + ([base] if base else []))
        for a in node.names:
            self.alias[a.asname or a.name] = f"{base}.{a.name}" if base else a.name

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._classes.append(node.name)
        self.generic_visit(node)
        self._classes.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        qual = ".".join([*self._classes, node.name])
        info = {"line": node.lineno, "calls": [], "names": set(), "dynamic": [],
                "cls": self._classes[-1] if self._classes else None, "routes": _routes(node)}
        self.funcs[qual] = info
        self._stack.append(info)
        self.generic_visit(node)
        self._stack.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_If(self, node: ast.If) -> None:
        t = node.test
        if (not self._stack and isinstance(t, ast.Compare) and isinstance(t.left, ast.Name)
                and t.left.id == "__name__"):
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call):
                    self.main_calls.append(sub)
        self.generic_visit(node)

    def _info(self) -> dict:
        return self._stack[-1] if self._stack else self.module_info

    def visit_Name(self, node: ast.Name) -> None:
        if node.id in self.alias:
            self._info()["names"].add(node.id)

    def visit_Call(self, node: ast.Call) -> None:
        info = self._info()
        f = node.func
        name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
        if name in DYNAMIC or (isinstance(f, ast.Call) and isinstance(f.func, ast.Name) and f.func.id in DYNAMIC):
            info["dynamic"].append(f"{name or 'getattr'} (line {node.lineno})")
        info["calls"].append(f)
        self.generic_visit(node)


def _routes(node) -> list[str]:
    out = []
    for d in node.decorator_list:
        if (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr in ROUTE_VERBS
                and d.args and isinstance(d.args[0], ast.Constant) and isinstance(d.args[0].value, str)):
            out.append(f"{d.func.attr.upper()} {d.args[0].value}")
    return out


def _dotted(f) -> str | None:
    parts = []
    while isinstance(f, ast.Attribute):
        parts.append(f.attr)
        f = f.value
    if isinstance(f, ast.Name):
        parts.append(f.id)
        return ".".join(reversed(parts))
    return None


def _distributions() -> dict[str, list[str]]:
    try:
        return metadata.packages_distributions()
    except Exception:
        return {}


def _requires(dist: str) -> list[str]:
    try:
        reqs = metadata.requires(dist) or []
    except metadata.PackageNotFoundError:
        return []
    try:
        from packaging.requirements import Requirement
    except ImportError:
        Requirement = None
    out = []
    for r in reqs:
        if Requirement:
            try:
                req = Requirement(r)
            except Exception:
                continue
            if req.marker and not req.marker.evaluate({"extra": ""}):
                continue  # extras and other platforms' requirements are not in this environment
            out.append(_norm(req.name))
        elif "extra ==" not in r and "platform" not in r:
            out.append(_norm(re.split(r"[\s;<>=!~\[(]", r, maxsplit=1)[0]))
    return out


def _version(dist: str) -> str:
    try:
        return metadata.version(dist)
    except metadata.PackageNotFoundError:
        return "?"


def ingest_repo(root: str | Path, graph: EvidenceGraph | None = None, max_depth: int = 2) -> EvidenceGraph:
    """Scan ``root`` and return an evidence graph of its code, tests, entry points and packages."""
    root = Path(root).resolve()
    g = graph or EvidenceGraph(root=root)
    scans: dict[str, _Scan] = {}
    rels: dict[str, Path] = {}
    files = list(_py_files(root))
    names: dict[str, int] = {}
    for path, rel in files:
        names[_module_name(path, root)] = names.get(_module_name(path, root), 0) + 1
    internal = set(names)
    for path, rel in files:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (SyntaxError, UnicodeDecodeError):
            continue
        mod = _module_name(path, root)
        if names[mod] > 1:  # two files share an import name (e.g. tests/ of sibling projects)
            mod = ".".join(rel.with_suffix("").parts)
        scan = _Scan(mod, internal)
        scan.visit(tree)
        scans[mod], rels[mod] = scan, rel
    tops = {m.split(".")[0] for m in internal}
    stdlib = set(sys.stdlib_module_names)
    dists = _distributions()

    nodes: dict[str, tuple[str, dict]] = {}
    edges: list[tuple[str, str, str, str]] = []
    fn_ids: dict[tuple[str, str], str] = {}   # (module, qual) -> node id

    def node(nid: str, kind: str, text: str, **props) -> str:
        nodes.setdefault(nid, (kind, {"text": text, **props}))
        return nid

    def package(top: str) -> str | None:
        if top in stdlib or top in tops or top.startswith("_"):
            return None
        names = dists.get(top) or [top]
        if not dists.get(top) and _version(top) == "?":
            return None  # not installed: a local script directory, not a pip package
        names = sorted(names, key=lambda n: _norm(n) != _norm(top))  # namespace packages: prefer the dist named like the import
        dist = _norm(names[0])
        pid = f"pkg:{dist}"
        node(pid, "PackageVersion", f"{dist} {_version(names[0])}")
        return pid

    for mod, scan in scans.items():
        rel = rels[mod]
        mid = node(f"mod:{mod}", "Module", rel.as_posix(), path=rel.as_posix())
        for qual, info in scan.funcs.items():
            name = qual.split(".")[-1]
            kind = "Test" if _is_test(rel, name) else "Function"
            prefix = {"Test": "test", "Function": "fn"}[kind]
            fid = node(f"{prefix}:{mod}.{qual}", kind, f"{mod}.{qual}", path=rel.as_posix(), line=info["line"])
            fn_ids[(mod, qual)] = fid
            edges.append((fid, "DEPENDS_ON", mid, "module"))

    def resolve(mod: str, scan: _Scan, info: dict, owner: str):
        for dyn in info["dynamic"]:
            uid = node(f"unknown:{owner}:{dyn}", "Unknown", f"dynamic call: {dyn}")
            edges.append((owner, "UNKNOWN_CALL", uid, dyn))
        for alias in info["names"]:
            target = scan.alias[alias]
            top = target.split(".")[0]
            if top in tops:
                continue
            pid = package(top)
            if pid:
                edges.append((owner, "USES", pid, f"uses {alias}"))
        for f in info["calls"]:
            dotted = _dotted(f)
            if not dotted:
                continue
            head, _, rest = dotted.partition(".")
            qual = None
            if head == "self" and info.get("cls") and rest and "." not in rest:
                qual = f"{info['cls']}.{rest}"
                if (mod, qual) in fn_ids:
                    edges.append((owner, "CALLS", fn_ids[(mod, qual)], dotted))
                continue
            if head in scan.alias:
                full = scan.alias[head] + (f".{rest}" if rest else "")
                for cut in range(len(full.split(".")), 0, -1):
                    parts = full.split(".")
                    m, q = ".".join(parts[:cut]), ".".join(parts[cut:])
                    if m in scans and q:
                        for cand in (q, f"{q}.__init__"):
                            if (m, cand) in fn_ids:
                                edges.append((owner, "CALLS", fn_ids[(m, cand)], dotted))
                                break
                        break
            elif not rest:
                for cand in (head, f"{head}.__init__"):
                    if (mod, cand) in fn_ids:
                        edges.append((owner, "CALLS", fn_ids[(mod, cand)], dotted))
                        break

    for mod, scan in scans.items():
        resolve(mod, scan, scan.module_info, f"mod:{mod}")
        for qual, info in scan.funcs.items():
            fid = fn_ids[(mod, qual)]
            resolve(mod, scan, info, fid)
            for route in info["routes"]:
                eid = node(f"ep:{route}", "EntryPoint", route)
                edges.append((eid, "CALLS", fid, "route"))
        if scan.main_calls:
            eid = node(f"ep:main:{mod}", "EntryPoint", f"python -m {mod}")
            tmp = {"calls": [c.func for c in scan.main_calls], "names": set(), "dynamic": [], "cls": None}
            before = len(edges)
            resolve(mod, scan, tmp, eid)
            if len(edges) == before:
                edges.append((eid, "DEPENDS_ON", f"mod:{mod}", "main guard"))

    pyproject = root / "pyproject.toml"
    if pyproject.exists():
        try:
            scripts = tomllib.loads(pyproject.read_text()).get("project", {}).get("scripts", {})
        except tomllib.TOMLDecodeError:
            scripts = {}
        for cmd, target in scripts.items():
            m, _, q = target.partition(":")
            eid = node(f"ep:cli:{cmd}", "EntryPoint", f"{cmd} (console script)")
            if (m, q) in fn_ids:
                edges.append((eid, "CALLS", fn_ids[(m, q)], "console script"))

    # transitive pip requirements of the packages the code uses
    frontier = [pid[4:] for pid in list(nodes) if pid.startswith("pkg:")]
    seen = set(frontier)
    for _ in range(max_depth):
        nxt = []
        for dist in frontier:
            for req in _requires(dist):
                rid = f"pkg:{req}"
                node(rid, "PackageVersion", f"{req} {_version(req)}")
                edges.append((f"pkg:{dist}", "DEPENDS_ON", rid, "requires"))
                if req not in seen:
                    seen.add(req)
                    nxt.append(req)
        frontier = nxt

    # Method calls (``rx.remember()``) need the class of ``rx``; the function index works that out. Calls it
    # cannot settle become MAY_CALL edges: not part of the blast radius, but reported next to it.
    at = {(p["path"], p["line"]): nid for nid, (kind, p) in nodes.items() if kind in ("Function", "Test")}
    module_at = {p["path"]: nid for nid, (kind, p) in nodes.items() if kind == "Module"}
    index = CodeIndex(root, cache=False, js=False)
    direct = {(a, b) for a, rel, b, _ in edges if rel == "CALLS"}
    for fid, uses in index.uses.items():
        target = at.get((index.functions[fid].path, index.functions[fid].line))
        for u in uses:
            caller = index.functions.get(u.caller)
            source = at.get((caller.path, caller.line)) if caller else module_at.get(u.path)
            if not target or not source or u.kind != "call" or (source, target) in direct:
                continue
            edges.append((source, "CALLS" if u.certain else "MAY_CALL", target, f"line {u.line}"))
            if u.certain:
                direct.add((source, target))
    edges = [e for e in edges if e[1] != "MAY_CALL" or (e[0], e[2]) not in direct]

    for nid, (kind, props) in nodes.items():
        g.add_node(nid, kind, **props)
    for a, rel, b, why in dict.fromkeys(edges):
        if a != b and a in nodes and b in nodes:
            g.add_edge(a, rel, b, observed=False, evidence=why)
    return g
