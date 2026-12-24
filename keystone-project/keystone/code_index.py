"""Which functions a project has, who uses them, and which ones do the same job twice.

Python is read with ``ast``, JavaScript and TypeScript with the TypeScript compiler (``js_scan``). The project's
code is never imported or run, and no store is needed. The index is built from
the files as they are now, with a per-file cache in ``.keystone/``, so it cannot go stale.

Calls are followed through imports (including re-exports), ``self``, base classes, and variables whose class
follows from an assignment, an annotation or a return annotation. A method call on anything else is kept as a
**possible** use of every function with that name. So "no known callers" is never reported without the
possible ones, and it is not proof that a function is unused.
"""
from __future__ import annotations

import ast
import builtins
import hashlib
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from . import js_scan

CACHE_VERSION = 2
SKIP = {"venv", "env", "node_modules", "bower_components", "__pycache__", "build", "dist", "site-packages"}
MIN_TOKENS = 20         # smaller bodies are alike by nature
SAME_BODY = 0.8         # Dice similarity of the token triples of two bodies
SAME_NAME = 0.6         # overlap of the words in two names
_BUILTINS = set(dir(builtins))
_FUNC = (ast.FunctionDef, ast.AsyncFunctionDef)
_LITERAL = (ast.Constant, ast.JoinedStr, ast.List, ast.Tuple, ast.Dict, ast.Set, ast.ListComp, ast.DictComp,
            ast.SetComp, ast.GeneratorExp, ast.Compare, ast.Lambda)
_STOP = {"a", "an", "the", "of", "to", "in", "for", "and", "or", "is", "it", "with", "from", "by", "on", "as", "at",
         "this", "that", "be", "are", "if", "return", "returns", "self", "cls", "function", "get"}


# ---------------------------------------------------------------------- one file
def _dotted(e: ast.AST | None) -> str | None:
    parts = []
    while isinstance(e, ast.Attribute):
        parts.append(e.attr)
        e = e.value
    return ".".join([e.id, *reversed(parts)]) if isinstance(e, ast.Name) else None


def _annotation(e: ast.AST | None) -> list | None:
    """The class named by an annotation: ``X``, ``"X"``, ``X | None``, ``Optional[X]``. Containers give None."""
    if isinstance(e, ast.Constant) and isinstance(e.value, str):
        try:
            e = ast.parse(e.value, mode="eval").body
        except SyntaxError:
            return None
    if isinstance(e, ast.BinOp) and isinstance(e.op, ast.BitOr):
        sides = [s for s in (e.left, e.right) if not (isinstance(s, ast.Constant) and s.value is None)]
        return _annotation(sides[0]) if len(sides) == 1 else None
    if isinstance(e, ast.Subscript):
        if (_dotted(e.value) or "").split(".")[-1] in ("Optional", "Annotated", "Type", "Final", "ClassVar"):
            inner = e.slice.elts[0] if isinstance(e.slice, ast.Tuple) and e.slice.elts else e.slice
            return _annotation(inner)
        return ["ann", _dotted(e.value)] if _dotted(e.value) else None
    return ["ann", _dotted(e)] if _dotted(e) else None


class _File(ast.NodeVisitor):
    """Everything the index needs from one file, as plain data so that it can be cached."""

    def __init__(self) -> None:
        self.alias: dict[str, list] = {}       # name -> [level, dotted target]
        self.stars: list[list] = []
        self.functions: list[dict] = []
        self.classes: dict[str, dict] = {}
        self.uses: list[list] = []             # [owner, line, kind, name, receiver]
        self.variables: dict[str, list | None] = {}
        self.scope: list[tuple[str, str]] = []  # ("class" | "def", name)
        self.locals: list[dict[str, list | None]] = []

    # -- names ------------------------------------------------------------
    def _qual(self, name: str = "") -> str:
        return ".".join([n for _, n in self.scope] + ([name] if name else []))

    def _class(self) -> str | None:
        """The class whose method we are in, also from a function nested in that method."""
        for i in range(len(self.scope) - 1, 0, -1):
            if self.scope[i][0] == "def" and self.scope[i - 1][0] == "class":
                return ".".join(n for _, n in self.scope[:i])
        return None

    def _known(self, name: str) -> tuple[bool, list | None]:
        for env in reversed(self.locals):
            if name in env:
                return True, env[name]
        return False, None

    def _type(self, e: ast.AST) -> list | None:
        """What an expression evaluates to, as far as the text says; resolved against other files later."""
        if isinstance(e, _LITERAL):
            return ["external"]
        if isinstance(e, ast.Name):
            local, t = self._known(e.id)
            return t if local else ["name", e.id]
        if isinstance(e, ast.Attribute):
            base = self._type(e.value)
            return ["attr", base, e.attr] if base else None
        if isinstance(e, ast.Call):
            f = self._type(e.func)
            return ["call", f] if f else None
        if isinstance(e, ast.Await):
            return self._type(e.value)
        if isinstance(e, ast.IfExp):
            a, b = self._type(e.body), self._type(e.orelse)
            return a if a == b else None
        return None

    def _bind(self, target: ast.AST, t: list | None) -> None:
        env = self.locals[-1] if self.locals else self.variables if not self.scope else None
        if isinstance(target, ast.Name):
            if env is not None:
                env[target.id] = t if target.id not in env or env[target.id] == t else None
            elif self.scope[-1][0] == "class":
                self.classes[self._qual()]["attrs"][target.id] = t
        elif isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self":
            if cls := self._class():
                attrs = self.classes[cls]["attrs"]
                attrs[target.attr] = t if target.attr not in attrs or attrs[target.attr] == t else None
        elif isinstance(target, (ast.Tuple, ast.List)):
            for x in target.elts:
                self._bind(x.value if isinstance(x, ast.Starred) else x, None)

    # -- definitions --------------------------------------------------------
    def visit_Import(self, node: ast.Import) -> None:
        for a in node.names:
            self.alias[a.asname or a.name.split(".")[0]] = [0, a.name if a.asname else a.name.split(".")[0]]

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        base = node.module or ""
        for a in node.names:
            if a.name == "*":
                self.stars.append([node.level, base])
            else:
                self.alias[a.asname or a.name] = [node.level, f"{base}.{a.name}" if base else a.name]

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for x in [*node.decorator_list, *node.bases, *[k.value for k in node.keywords]]:
            self.visit(x)
        self.classes[self._qual(node.name)] = {"bases": [_dotted(b) for b in node.bases], "attrs": {}}
        self.scope.append(("class", node.name))
        env, self.locals = self.locals, []
        for x in node.body:
            self.visit(x)
        self.locals = env
        self.scope.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        a = node.args
        params = a.posonlyargs + a.args + a.kwonlyargs
        for x in [*node.decorator_list, *a.defaults, *[d for d in a.kw_defaults if d]]:
            self.visit(x)
        method = bool(self.scope) and self.scope[-1][0] == "class"
        decorators = [(_dotted(d.func if isinstance(d, ast.Call) else d) or "").split(".")[-1] for d in node.decorator_list]
        env: dict[str, list | None] = {}
        for i, p in enumerate(params):
            env[p.arg] = _annotation(p.annotation)
            if method and i == 0 and "staticmethod" not in decorators:
                env[p.arg] = ["self", self._qual()] if "classmethod" not in decorators else ["class", self._qual()]
        for extra in (a.vararg, a.kwarg):
            if extra:
                env[extra.arg] = ["external"]
        tokens = _tokens(node)
        self.functions.append({
            "qual": self._qual(node.name), "line": node.lineno, "end": node.end_lineno, "method": method,
            "nested": any(k == "def" for k, _ in self.scope),
            "params": [p.arg for i, p in enumerate(params) if not (method and i == 0 and "staticmethod" not in decorators)],
            "signature": _signature(node), "returns": _annotation(node.returns), "decorators": decorators,
            "doc": " ".join((ast.get_docstring(node) or "").split())[:600], "size": len(tokens),
            "body": hashlib.sha256("\x1f".join(tokens).encode()).hexdigest()[:20], "grams": _grams(tokens)})
        self.scope.append(("def", node.name))
        self.locals.append(env)
        for x in node.body:
            self.visit(x)
        self.locals.pop()
        self.scope.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    # -- variables ------------------------------------------------------------
    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        t = self._type(node.value)
        for target in node.targets:
            if not isinstance(target, ast.Name):
                self.visit(target)
            self._bind(target, t)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value:
            self.visit(node.value)
        self._bind(node.target, _annotation(node.annotation))

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self.visit(node.value)
        self._bind(node.target, self._type(node.value))

    def _loop(self, node) -> None:
        self._bind(node.target, None)
        self.generic_visit(node)

    visit_For = visit_AsyncFor = visit_comprehension = _loop

    def _comprehension(self, node) -> None:
        for g in node.generators:  # the loop variables come first, though they are written last
            self._bind(g.target, None)
        self.generic_visit(node)

    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = _comprehension

    def visit_Lambda(self, node: ast.Lambda) -> None:
        a = node.args
        self.locals.append({p.arg: None for p in [*a.posonlyargs, *a.args, *a.kwonlyargs, *filter(None, (a.vararg, a.kwarg))]})
        self.generic_visit(node)
        self.locals.pop()

    def visit_With(self, node) -> None:
        for item in node.items:
            self.visit(item.context_expr)
            if item.optional_vars is not None:
                self._bind(item.optional_vars, self._type(item.context_expr))
        for x in node.body:
            self.visit(x)

    visit_AsyncWith = visit_With

    # -- uses -------------------------------------------------------------------
    def _use(self, node: ast.AST, kind: str, e: ast.AST) -> None:
        if isinstance(e, ast.Name):
            local, t = self._known(e.id)
            if not local or kind == "call" and t:
                self.uses.append([self._qual(), node.lineno, kind, e.id, None if not local else t])
        elif isinstance(e, ast.Attribute):
            self.uses.append([self._qual(), node.lineno, kind, "." + e.attr, self._type(e.value)])

    def visit_Call(self, node: ast.Call) -> None:
        f = node.func
        self._use(node, "call", f)
        if isinstance(f, ast.Attribute):
            self.visit(f.value)
        elif not isinstance(f, ast.Name):
            self.visit(f)
        for x in [*node.args, *[k.value for k in node.keywords]]:
            self.visit(x)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            self._use(node, "reference", node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if isinstance(node.ctx, ast.Load):
            self._use(node, "reference", node)
        self.visit(node.value)


def _signature(node) -> str:
    text = ast.unparse(node.args)
    return f"({text})" + (f" -> {ast.unparse(node.returns)}" if node.returns else "")


def _tokens(fn) -> list[str]:
    """The body as tokens, with local names numbered in order of appearance: renaming a variable changes nothing."""
    body = fn.body[1:] if ast.get_docstring(fn) is not None else fn.body
    names: dict[str, str] = {}
    a = fn.args
    local = {p.arg for p in [*a.posonlyargs, *a.args, *a.kwonlyargs, *filter(None, (a.vararg, a.kwarg))]}
    for x in body:
        local |= {n.id for n in ast.walk(x) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
        local |= {n.arg for n in ast.walk(x) if isinstance(n, ast.arg)}
    out: list[str] = []

    def walk(n: ast.AST) -> None:
        if isinstance(n, (ast.Load, ast.Store, ast.Del)):
            return
        if isinstance(n, ast.Name):
            out.append(names.setdefault(n.id, f"v{len(names)}") if n.id in local else n.id)
            return
        if isinstance(n, ast.arg):
            out.append(names.setdefault(n.arg, f"v{len(names)}"))
            return
        out.append(type(n).__name__)
        if isinstance(n, ast.Constant):
            out.append(repr(n.value)[:80])
        for f in ("attr", "name", "arg", "module"):
            if isinstance(v := getattr(n, f, None), str):
                out.append(v)
        for c in ast.iter_child_nodes(n):
            walk(c)

    for x in body:
        walk(x)
    return out


def _grams(tokens: list[str]) -> list[int]:
    """Hashes of all token triples, for comparing bodies."""
    if len(tokens) < MIN_TOKENS:
        return []
    return sorted(int.from_bytes(hashlib.blake2b("\x1f".join(tokens[i:i + 3]).encode(), digest_size=4).digest(), "big")
                  for i in range(len(tokens) - 2))


def _compact(functions: list[dict]) -> list[dict]:
    """Replace the tokens of each function by what the index compares."""
    out = []
    for f in functions:
        t = f.pop("tokens")
        out.append({**f, "size": len(t), "body": hashlib.sha256("\x1f".join(t).encode()).hexdigest()[:20], "grams": _grams(t)})
    return out


def functions_in(root: Path, rel: str, text: str) -> list[dict]:
    """The functions of one file given as text. Raises SyntaxError if it does not parse."""
    if not js_scan.is_js(rel):
        return scan_source(text)["functions"]
    found = js_scan.functions(root, [{"path": rel, "text": text}])[rel]
    if found is None:
        raise SyntaxError(rel)
    return _compact(found)


def scan_source(text: str) -> dict:
    v = _File()
    v.visit(ast.parse(text))
    return {k: getattr(v, k) for k in ("alias", "stars", "functions", "classes", "uses", "variables")}


# ---------------------------------------------------------------------- the project
@dataclass
class Function:
    id: str                # module.Class.name
    module: str
    qual: str
    path: str
    line: int
    signature: str
    doc: str
    params: list[str]
    size: int
    body: str
    grams: list[int] = field(repr=False)
    method: bool = False
    nested: bool = False
    test: bool = False
    decorators: list[str] = field(default_factory=list)
    end: int = 0
    language: str = "python"  # python | js (JavaScript and TypeScript)

    @property
    def name(self) -> str:
        return self.qual.rsplit(".", 1)[-1]

    @property
    def place(self) -> str:
        return f"{self.path}:{self.line}"


@dataclass(frozen=True)
class Use:
    caller: str            # function id, or the module for code outside functions
    path: str
    line: int
    kind: str              # call | reference
    certain: bool


@dataclass
class Match:
    function: Function
    why: str               # identical | similar | name
    score: float


def words(text: str) -> list[str]:
    """``roundInvoice_totals`` -> round, invoice, total. Endings are cut roughly, the same way on both sides."""
    text = re.sub(r"([a-z0-9])([A-Z])|([A-Z])([A-Z][a-z])", r"\1\3 \2\4", text)
    out = []
    for w in re.findall(r"[a-z]+|\d+", text.lower()):
        if len(w) > 4:
            w = re.sub(r"(?:ation|ating|ated|ates|ate|ings?|ied|ies|ed|es|s|e|y)$", "", w) or w
        elif len(w) == 4 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        if w not in _STOP:
            out.append(w)
    return out


def _is_test(rel: Path) -> bool:
    return any(p in ("test", "tests", "__tests__", "__mocks__", "e2e") for p in rel.parts[:-1]) or \
        rel.name.startswith("test_") or rel.name == "conftest.py" or bool(re.search(r"\.(test|spec)\.[cm]?[jt]sx?$", rel.name))


class CodeIndex:
    """The functions of one project. ``CodeIndex(root)`` scans; files that did not change come from the cache."""

    def __init__(self, root: str | Path = ".", cache: bool = True, js: bool = True) -> None:
        self.root = Path(root).resolve()
        self.js = js
        self.js_problem: str | None = None  # why JavaScript and TypeScript could not be read (completely)
        self._js_linked = False
        self.cache_path = self.root / ".keystone" / "functions.json"
        self.unreadable: list[str] = []
        self.previous = self._load() if cache else {}
        self.files = self._scan()
        if cache and self.files != self.previous:
            self._save()
        self._link()

    # -- files ------------------------------------------------------------
    def _paths(self) -> Iterator[Path]:
        for folder, dirs, names in os.walk(self.root):
            dirs[:] = sorted(d for d in dirs if d not in SKIP and not d.startswith(".") and not d.endswith(".egg-info")
                             and not (Path(folder) / d / "pyvenv.cfg").exists())
            yield from (Path(folder) / n for n in sorted(names) if n.endswith(".py") or self.js and js_scan.is_js(n))

    def _load(self) -> dict[str, dict]:
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            return data["files"] if data["version"] == CACHE_VERSION else {}
        except (OSError, ValueError, KeyError, TypeError):
            return {}

    def _save(self) -> None:
        try:
            self.cache_path.parent.mkdir(exist_ok=True)
            ignore = self.cache_path.parent / ".gitignore"
            if not ignore.exists():
                ignore.write_text("*\n")
            tmp = self.cache_path.with_name(f"functions.{os.getpid()}.tmp")
            tmp.write_text(json.dumps({"version": CACHE_VERSION, "files": self.files}), encoding="utf-8")
            os.replace(tmp, self.cache_path)
        except OSError:
            pass  # a read-only project still works, only slower

    def _scan(self) -> dict[str, dict]:
        out = {}
        js: dict[str, list[int]] = {}
        for p in self._paths():
            rel = p.relative_to(self.root).as_posix()
            try:
                st = p.stat()
                stamp = [st.st_mtime_ns, st.st_size]
                old = self.previous.get(rel)
                if old and old["stamp"] == stamp:
                    out[rel] = old
                    continue
                if not rel.endswith(".py"):
                    if st.st_size <= js_scan.MAX_BYTES:
                        js[rel] = stamp
                        out[rel] = {}  # keeps the order; filled below
                    continue
                out[rel] = {"stamp": stamp, **json.loads(json.dumps(scan_source(p.read_text(encoding="utf-8"))))}
            except (OSError, SyntaxError, ValueError, RecursionError):
                self.unreadable.append(rel)
                if old := self.previous.get(rel):  # half-finished edit: keep what we knew
                    out[rel] = old
        if js:
            found: dict[str, list[dict] | None] = {}
            try:
                found = js_scan.functions(self.root, [{"path": rel} for rel in js])
            except js_scan.Unavailable as e:
                self.js_problem = f"{len(js)} JavaScript/TypeScript file(s) were not read: {e}"
            for rel, stamp in js.items():
                if found.get(rel) is not None:
                    out[rel] = {"stamp": stamp, "functions": _compact(found[rel])}
                    continue
                if not self.js_problem:
                    self.unreadable.append(rel)
                if old := self.previous.get(rel):
                    out[rel] = old
                else:
                    del out[rel]
        return out

    def _module(self, rel: str) -> str:
        path = self.root / rel
        parts = [] if path.stem == "__init__" else [path.stem]
        d = path.parent
        while d != self.root and (d / "__init__.py").exists():
            parts.insert(0, d.name)
            d = d.parent
        return ".".join(parts) or path.parent.name

    # -- linking ----------------------------------------------------------
    def _link(self) -> None:
        named = {rel: self._module(rel) for rel in self.files if rel.endswith(".py")}
        twice = {m for m, n in Counter(named.values()).items() if n > 1}
        self.modules = {(Path(rel).with_suffix("").as_posix().replace("/", ".") if m in twice else m): rel
                        for rel, m in named.items()}
        self.functions: dict[str, Function] = {}
        for mod, rel in self.modules.items():
            for f in self.files[rel]["functions"]:
                fid = f"{mod}.{f['qual']}"  # a later definition replaces an earlier one, as Python does
                self.functions[fid] = Function(
                    fid, mod, f["qual"], rel, f["line"], f["signature"], f["doc"], f["params"], f["size"], f["body"],
                    f["grams"], f["method"], f["nested"], _is_test(Path(rel)), f["decorators"], f["end"])
        self._returns = {f"{m}.{f['qual']}": (m, f["returns"]) for m, rel in self.modules.items()
                         for f in self.files[rel]["functions"]}
        self._tops = {m.split(".")[0] for m in self.modules}
        # Packages need no __init__.py, so ``foreman.graph`` can also be any ``.../foreman/graph.py``.
        self._tails: dict[str, set[str]] = defaultdict(set)
        for mod, rel in self.modules.items():
            parts = list(Path(rel).with_suffix("").parts)
            parts = parts[:-1] if parts[-1] == "__init__" else parts
            for i in range(len(parts) - 1):
                self._tails[".".join(parts[i:])].add(mod)
        self._names = {f.name for f in self.functions.values()}
        by_name: dict[str, list[str]] = defaultdict(list)
        for f in self.functions.values():
            if not f.nested:
                by_name[f.name].append(f.id)
        self.uses: dict[str, list[Use]] = defaultdict(list)
        for mod, rel in self.modules.items():
            for owner, line, kind, name, recv in self.files[rel]["uses"]:
                caller = f"{mod}.{owner}" if owner else mod
                target, known = self._target(mod, owner, name, recv)
                if target:
                    self._add(target, Use(caller, rel, line, kind, True))
                elif not known and name.startswith("."):
                    for fid in by_name.get(name[1:], ()):
                        f = self.functions[fid]
                        if kind == "call" or "property" in f.decorators or "cached_property" in f.decorators:
                            self._add(fid, Use(caller, rel, line, kind, False))

        # JavaScript and TypeScript: modules go by path, src/api/client.fetchUser
        paths = [rel for rel in self.files if not rel.endswith(".py")]
        bare = Counter(rel.rsplit(".", 1)[0] for rel in paths)
        self._js_module = {rel: rel if bare[rel.rsplit(".", 1)[0]] > 1 else rel.rsplit(".", 1)[0] for rel in paths}
        for rel, mod in self._js_module.items():
            for f in self.files[rel]["functions"]:
                fid = f"{mod}.{f['qual']}"
                self.functions[fid] = Function(
                    fid, mod, f["qual"], rel, f["line"], f["signature"], f["doc"], f["params"], f["size"], f["body"],
                    f["grams"], f["method"], f["nested"], _is_test(Path(rel)), f["decorators"], f["end"], "js")

    def _js_uses(self) -> list[dict]:
        """Uses across all JavaScript and TypeScript files. This needs the type checker, so it is done on demand."""
        cache = self.cache_path.with_name("js-uses.json")
        key = hashlib.sha256(json.dumps([[r, self.files[r]["stamp"]] for r in sorted(self._js_module)]).encode()).hexdigest()
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
            if data["key"] == key and data["version"] == CACHE_VERSION:
                return data["uses"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        found = js_scan.uses(self.root, sorted(self._js_module))
        if cache.parent.exists():
            try:
                tmp = cache.with_name(f"js-uses.{os.getpid()}.tmp")
                tmp.write_text(json.dumps({"version": CACHE_VERSION, "key": key, "uses": found}), encoding="utf-8")
                os.replace(tmp, cache)
            except OSError:
                pass
        return found

    def _link_js(self) -> None:
        self._js_linked = True
        try:
            found = self._js_uses()
        except js_scan.Unavailable as e:
            self.js_problem = f"uses in JavaScript/TypeScript could not be worked out: {e}"
            return
        by_name: dict[str, list[str]] = defaultdict(list)
        for f in self.functions.values():
            if f.language == "js" and not f.nested:
                by_name[f.name].append(f.id)
        for u in found:
            mod = self._js_module[u["path"]]
            use = Use(f"{mod}.{u['owner']}" if u["owner"] else mod, u["path"], u["line"], u["kind"], u["certain"])
            if "to" in u:
                fid = f"{self._js_module[u['to'][0]]}.{u['to'][1]}"
                if fid in self.functions:
                    self._add(fid, use)
                continue
            for fid in by_name.get(u["name"], ()):
                if use.kind == "call" or "property" in self.functions[fid].decorators:
                    self._add(fid, use)

    def _add(self, fid: str, use: Use) -> None:
        if use.caller != fid and use not in self.uses[fid]:
            self.uses[fid].append(use)

    def _target(self, mod: str, owner: str, name: str, recv: list | None) -> tuple[str | None, bool]:
        """``(function id, whether we know what is called)``. Known and no id means: not one of ours."""
        if not name.startswith("."):
            if recv:  # a local variable that holds something callable
                got = self._value(mod, recv)
            else:
                got = None
                scope = owner.split(".") if owner else []
                while scope and not got:  # functions nested in this one, then in the one around it
                    fid = ".".join([mod, *scope, name])
                    got = ("def", fid) if fid in self.functions and not self.functions[fid].method else None
                    scope.pop()
                got = got or self._symbol(mod, name)
            return self._callable(got), got is not None
        base = self._value(mod, recv) if recv else None
        if base is None:
            return None, False
        got = self._member(base, name[1:])
        return self._callable(got), got is not None

    def _callable(self, got: tuple | None) -> str | None:
        if got and got[0] == "def":
            return got[1]
        if got and got[0] == "class":
            init = self._method(got[1], "__init__")
            return init[1] if init and init[0] == "def" else None
        return None

    def _symbol(self, mod: str, name: str, depth: int = 0) -> tuple | None:
        """What a dotted name means inside a module."""
        if depth > 8 or mod not in self.modules:
            return None
        head, _, rest = name.partition(".")
        data = self.files[self.modules[mod]]
        got: tuple | None = None
        if f"{mod}.{head}" in self.functions:
            got = ("def", f"{mod}.{head}")
        elif head in data["classes"]:
            got = ("class", f"{mod}:{head}")
        elif head in data["alias"]:
            level, target = data["alias"][head]
            got = self._absolute(self._relative(mod, level, target), depth + 1, mod)
        elif head in data["variables"]:
            t = data["variables"][head]
            got = self._value(mod, t, depth + 1) if t and t != ["name", head] else None
        else:
            for level, base in data["stars"]:
                base = self._relative(mod, level, base)
                if base in self.modules and (got := self._symbol(base, head, depth + 1)):
                    break
            else:
                if f"{mod}.{head}" in self.modules:
                    got = ("module", f"{mod}.{head}")
                elif head in _BUILTINS and not data["stars"]:
                    got = ("external",)
        for part in rest.split(".") if rest else ():
            got = self._member(got, part, depth + 1) if got else None
        return got

    def _relative(self, mod: str, level: int, target: str) -> str:
        if not level:
            return target
        parts = mod.split(".")
        up = level - (Path(self.modules[mod]).name == "__init__.py")
        return ".".join([*parts[:len(parts) - up], *([target] if target else [])])

    def _absolute(self, full: str, depth: int, importer: str) -> tuple | None:
        parts = full.split(".")
        here = Path(self.modules[importer]).parent
        if parts[0] in sys.stdlib_module_names and not (self.root / here / f"{parts[0]}.py").exists():
            return ("external",)
        for cut in range(len(parts), 0, -1):
            m = ".".join(parts[:cut])
            if m not in self.modules and len(tail := self._tails.get(m, ())) == 1:
                m = next(iter(tail))
            if m in self.modules:
                got: tuple | None = ("module", m)
                for part in parts[cut:]:
                    got = self._member(got, part, depth + 1) if got else None
                return got
        # A package without __init__ or a module we could not read is ours, but unknown.
        ours = parts[0] in self._tops or any(t.split(".")[0] == parts[0] for t in self._tails)
        return None if ours or (self.root / parts[0]).is_dir() else ("external",)

    def _member(self, base: tuple, name: str, depth: int = 0) -> tuple | None:
        if depth > 12:
            return None
        if base[0] == "external":
            return base
        if base[0] == "module":
            return self._symbol(base[1], name, depth + 1)
        if base[0] in ("class", "object"):
            return self._method(base[1], name, depth)
        return None

    def _method(self, cls: str, name: str, depth: int = 0, seen: frozenset = frozenset()) -> tuple | None:
        """A method or attribute of a class, looked up through its bases."""
        mod, _, qual = cls.partition(":")
        if cls in seen or depth > 12:
            return None
        if f"{mod}.{qual}.{name}" in self.functions:
            return ("def", f"{mod}.{qual}.{name}")
        info = self.files[self.modules[mod]]["classes"].get(qual)
        if not info:
            return None
        if name in info["attrs"]:
            t = info["attrs"][name]
            return self._value(mod, t, depth + 1) if t else None
        outside = False  # inherits from a class we cannot see
        for b in info["bases"]:
            base = self._symbol(mod, b, depth + 1) if b else None
            if base and base[0] == "class":
                if got := self._method(base[1], name, depth + 1, seen | {cls}):
                    return got
            elif b != "object":
                outside = True
        if name == "__init__":
            return ("external",)  # the default constructor
        return ("external",) if outside and name not in self._names else None

    def _value(self, mod: str, t: list, depth: int = 0) -> tuple | None:
        """Resolve an expression recorded by ``_File._type``."""
        if depth > 12:
            return None
        kind = t[0]
        if kind == "external":
            return ("external",)
        if kind == "self":
            return ("object", f"{mod}:{t[1]}")
        if kind == "class":
            return ("class", f"{mod}:{t[1]}")
        if kind == "name":
            return self._symbol(mod, t[1], depth + 1)
        if kind == "ann":
            got = self._symbol(mod, t[1], depth + 1)
            return ("object", got[1]) if got and got[0] == "class" else got if got and got[0] == "external" and t[1] != "Any" and \
                not t[1].endswith(".Any") and not self._is_any(mod, t[1]) else None
        if kind == "attr":
            base = self._value(mod, t[1], depth + 1)
            got = self._member(base, t[2], depth + 1) if base else None
            if got and got[0] == "def" and "property" in self.functions[got[1]].decorators:
                return self._returned(got[1], depth)
            return got
        if kind == "call":
            f = self._value(mod, t[1], depth + 1)
            if not f:
                return None
            if f[0] == "class":
                return ("object", f[1])
            if f[0] == "def":
                return self._returned(f[1], depth)
            return f if f[0] == "external" and t[1] != ["name", "getattr"] else None
        return None

    def _is_any(self, mod: str, name: str) -> bool:
        alias = self.files[self.modules[mod]]["alias"].get(name)
        return bool(alias) and alias[1] in ("typing.Any", "typing.Self")

    def _returned(self, fid: str, depth: int) -> tuple | None:
        mod, returns = self._returns[fid]
        if not returns:
            return None
        if returns[1].split(".")[-1] == "Self" and self.functions[fid].method:
            return ("object", f"{mod}:{self.functions[fid].qual.rsplit('.', 1)[0]}")
        return self._value(mod, returns, depth + 1)

    # -- questions --------------------------------------------------------
    def lookup(self, name: str) -> list[Function]:
        """Functions by id, or by the last part(s) of it: ``guard.write``, ``Plumbline.remember``, ``remember``."""
        name = name.removeprefix("fn:")
        if name in self.functions:
            return [self.functions[name]]
        return [f for f in self.functions.values() if f.id.endswith(("." + name, "/" + name))]

    def callers(self, fid: str) -> list[Use]:
        if self.functions[fid].language == "js" and not self._js_linked:
            self._link_js()
        return sorted(self.uses.get(fid, []), key=lambda u: (not u.certain, u.path, u.line))

    def find(self, query: str, limit: int = 10, tests: bool = False) -> list[Match]:
        """Functions whose name, docstring, parameters or module share words with ``query`` (BM25)."""
        docs = []
        for f in self.functions.values():
            if (tests or not f.test) and not f.nested:
                docs.append((f, Counter(words(f.name) * 3 + words(f.doc) + words(" ".join(f.params))
                                        + words(f.id.rsplit(".", 1)[0]))))
        if not docs:
            return []
        wanted = list(dict.fromkeys(words(query)))
        mean = sum(sum(c.values()) for _, c in docs) / len(docs) or 1
        seen = Counter(w for _, c in docs for w in wanted if w in c)
        out = []
        for f, c in docs:
            length = 0.4 + 0.6 * sum(c.values()) / mean
            hit = [w for w in wanted if c[w]]
            score = sum(math.log(1 + (len(docs) - seen[w] + 0.5) / (seen[w] + 0.5)) * c[w] * 2.2 / (c[w] + 1.2 * length)
                        for w in hit)
            if hit:
                out.append(Match(f, f"{len(hit)} of {len(wanted)} words", round(score * len(hit) / len(wanted), 3)))
        return sorted(out, key=lambda m: (-m.score, m.function.id))[:limit]

    def similar(self, fid: str, tests: bool = False) -> list[Match]:
        """Other functions that seem to do the job of ``fid``, best first."""
        me = self.functions[fid]
        mine, my_words = Counter(me.grams), set(words(me.name))
        out = []
        for f in self.functions.values():
            if f.id == fid or f.nested or f.language != me.language or (f.test and not tests):
                continue
            if me.size >= MIN_TOKENS and f.body == me.body:
                out.append(Match(f, "identical", 1.0))
                continue
            if mine and f.grams and 0.5 < f.size / me.size < 2:
                dice = 2 * sum((mine & Counter(f.grams)).values()) / (len(me.grams) + len(f.grams))
                if dice >= SAME_BODY:
                    out.append(Match(f, "similar", round(dice, 2)))
                    continue
            other = set(words(f.name))
            # Methods of different classes often share a name on purpose, so names count for plain functions only.
            if len(my_words) > 1 and len(other) > 1 and not (me.method or f.method) and \
                    len(me.params) == len(f.params) and len(my_words & other) / len(my_words | other) >= SAME_NAME:
                out.append(Match(f, "name", round(len(my_words & other) / len(my_words | other), 2)))
        rank = {"identical": 0, "similar": 1, "name": 2}
        return sorted(out, key=lambda m: (rank[m.why], -m.score, m.function.id))

    def duplicates(self, min_tokens: int = MIN_TOKENS, tests: bool = False) -> list[dict[str, Any]]:
        """Groups of functions with the same or nearly the same body, largest saving first."""
        fns = [f for f in self.functions.values() if f.size >= max(min_tokens, MIN_TOKENS) and (tests or not f.test) and not f.nested]
        parent = {f.id: f.id for f in fns}

        def root(x: str) -> str:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        index: dict[int, list[int]] = defaultdict(list)
        counts = [Counter(f.grams) for f in fns]
        by_body: dict[str, str] = {}
        for i, f in enumerate(fns):
            if first := by_body.setdefault(f.body, f.id):
                parent[root(f.id)] = root(first)
            shared: Counter = Counter()
            for g in counts[i]:
                for j in index[g][:200]:
                    shared[j] += min(counts[i][g], counts[j][g])
                index[g].append(i)
            for j, n in shared.items():
                if 2 * n / (len(f.grams) + len(fns[j].grams)) >= SAME_BODY:
                    parent[root(f.id)] = root(fns[j].id)
        groups: dict[str, list[Function]] = defaultdict(list)
        for f in fns:
            groups[root(f.id)].append(f)
        out = [{"identical": len({f.body for f in g}) == 1, "size": min(f.size for f in g),
                "functions": sorted(g, key=lambda f: f.id)} for g in groups.values() if len(g) > 1]
        return sorted(out, key=lambda g: (-g["size"] * (len(g["functions"]) - 1), g["functions"][0].id))
