"""JavaScript and TypeScript in the function index. Needs Node and the typescript package."""
import io
import json
import os
import shutil
import textwrap

import pytest

from keystone import js_scan
from keystone.cli import main
from keystone.code_index import CodeIndex


def _compiler_missing(tmp):
    try:
        js_scan.functions(tmp, [{"path": "a.ts", "text": "let a = 1"}])
    except js_scan.Unavailable as e:
        return str(e)


@pytest.fixture
def repo(tmp_path):
    if why := _compiler_missing(tmp_path):
        if os.environ.get("KEYSTONE_REQUIRE_JS"):
            pytest.fail(why)
        pytest.skip(why)

    def write(files):
        for name, text in files.items():
            p = tmp_path / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(textwrap.dedent(text))
        return tmp_path
    return write


def _uses(index, name):
    [f] = index.lookup(name)
    return {(u.caller, u.certain) for u in index.callers(f.id)}


def test_every_way_to_write_a_function(repo):
    ix = CodeIndex(repo({"a.ts": """
        /** Adds numbers. */
        export function plain(a: number, b = 2): number { return a + b; }
        export const arrow = async (x) => x;
        /** From a variable. */
        const expr = function () { return 1; };
        export default function () { return 2; }
        class Box<T> {
          constructor(private v: T) {}
          get value() { return this.v; }
          put = (v: T) => { this.v = v; };
          static of<U>(u: U) { return new Box(u); }
          abstractLike(): void;
          abstractLike() {}
        }
        const api = { load() { return 1; }, save: () => 2 };
        function factory() { function inner() {} return { open() { return inner(); } }; }
        const Card = memo(function Named() { return 1; });
    """, "b.cjs": """
        exports.one = function () { return 1; };
        module.exports.two = () => 2;
        Thing.prototype.run = function () { return 3; };
        (function () { function hidden() { return 4; } hidden(); })();
    """, "types.d.ts": "declare function no(): void;", "x.min.js": "function no(){}"}), cache=False)
    a = {f.qual: f for f in ix.functions.values() if f.module == "a"}
    assert set(a) == {"plain", "arrow", "expr", "default", "Box.constructor", "Box.value", "Box.put", "Box.of", "Box.abstractLike",
                      "api.load", "api.save", "factory", "factory.inner", "factory.open", "Card"}
    assert a["plain"].signature == "(a: number, b = 2): number" and a["plain"].doc == "Adds numbers." and a["expr"].doc == "From a variable."
    assert a["factory.inner"].nested and not a["factory.open"].nested and a["Box.put"].method
    assert {f.qual for f in ix.functions.values() if f.module == "b"} == {"one", "two", "Thing.run", "hidden"}
    assert ix.unreadable == [] and ix.js_problem is None


STORE = """
    export class Base { close() { return 1; } }
    export class Store extends Base {
      constructor() { super(); }
      save(x: number) { return x; }
    }
    export const make = () => new Store();
"""


def test_uses_follow_types(repo):
    ix = CodeIndex(repo({"src/store.ts": STORE, "src/index.ts": "export * from './store';\n", "src/app.ts": """
        import { Store, make as build } from './index';
        import * as all from './store.js';
        import other from 'not-installed';
        export function direct() { new Store().save(1); }
        export function typed(s: Store) { s.save(1); s.close(); }
        export function inferred() { const s = build(); s.save(1); }
        export function space() { all.make().save(1); }
        export function unknown(s: any) { s.save(1); }
        export function foreign() { other.save(1); fetch('/').then((r) => r.json()); }
        export function passed() { return [1].map(build); }
        export function shorthand() { return { build }; }
    """, "src/plain.js": """
        const { make } = require('./store');
        function loose(s) { s.save(1); }
        function known() { const s = make(); s.save(2); }
    """}), cache=False)
    sure = {"src/app.direct", "src/app.typed", "src/app.inferred", "src/app.space", "src/plain.known"}
    assert _uses(ix, "Store.save") == {(c, True) for c in sure} | {("src/app.unknown", False), ("src/plain.loose", False)}
    assert _uses(ix, "Base.close") == {("src/app.typed", True)}
    assert _uses(ix, "store.make") == {(c, True) for c in ("src/app.inferred", "src/app.space", "src/app.passed", "src/app.shorthand", "src/plain.known")}
    assert _uses(ix, "Store.constructor") == {("src/app.direct", True), ("src/store.make", True)}


def test_interfaces_jsx_and_tsconfig_paths(repo):
    ix = CodeIndex(repo({"tsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["./src/*"]}, "strict": true}, // comment\n}',
                         "src/a.ts": "export interface Saver { save(): void }\nexport class Disk implements Saver { save() {} }\n",
                         "src/Card.tsx": "export function Card(p: { t: string }) { return <b>{p.t}</b>; }\nexport const onTap = () => 1;\n",
                         "src/App.tsx": """
        import { Card, onTap } from '@/Card';
        import type { Saver } from '@/a';
        export function App() { return <div onClick={onTap}><Card t="x" /></div>; }
        export function store(s: Saver) { s.save(); }
    """}), cache=False)
    assert _uses(ix, "Card.Card") == {("src/App.App", True)} == _uses(ix, "Card.onTap")
    assert _uses(ix, "Disk.save") == {("src/App.store", False)}      # some Saver; which one is not in the text


def test_packages_of_one_repository_are_read_from_source(repo):
    ix = CodeIndex(repo({
        "packages/core/package.json": '{"name": "@me/core", "main": "dist/index.js"}',
        "packages/core/src/index.ts": "export { parse } from './parse';\n", "packages/core/src/parse.ts": "export function parse(q: string) { return q; }\n",
        "packages/core/dist/index.js": "export function parse(q) { return q; }\n",
        "packages/web/package.json": '{"name": "@me/web"}',
        "packages/web/main.js": "import { parse } from '@me/core';\nexport function run() { return parse('x'); }\n"}), cache=False)
    [f] = ix.lookup("parse.parse")
    assert f.path == "packages/core/src/parse.ts" and _uses(ix, "parse.parse") == {("packages/web/main.run", True)}


TOTAL = """
    /** Round the total of an invoice. */
    export function roundTotal(amounts: number[], places = 2): number {
      let total = 0;
      for (const amount of amounts) { if (amount != null) total += amount; }
      return Number(total.toFixed(places));
    }
"""
COPY = """
    export const addUp = (values, digits = 2) => {
      let result = 0;
      for (const v of values) { if (v != null) result += v; }
      return Number(result.toFixed(digits));
    };
"""


def test_duplicates_across_typescript_and_javascript_but_not_python(repo):
    ix = CodeIndex(repo({"billing.ts": TOTAL, "report.js": COPY, "billing.test.ts": COPY, "py.py": "def round_total(amounts, places): return 1\n",
                         "add.js": "export const plus = (a, b) => a + b;\n", "add2.js": "export function sum(x, y) { return x + y; }\n"}), cache=False)
    [group] = ix.duplicates()
    assert group["identical"] and [f.id for f in group["functions"]] == ["billing.roundTotal", "report.addUp"]
    assert [m.function.id for m in ix.similar("billing.roundTotal")] == ["report.addUp"]
    assert {m.function.id for m in ix.find("round invoice totals", 2)} == {"billing.roundTotal", "py.round_total"}


def test_operators_and_strings_count(repo):
    ix = CodeIndex(repo({"a.js": COPY, "b.js": COPY.replace("addUp", "less").replace("+= v", "-= v")}), cache=False)
    [m] = ix.similar("a.addUp")
    assert m.why == "similar"


def test_cache_broken_files_and_missing_compiler(repo, monkeypatch):
    root = repo({"a.ts": "export function one() { return 1; }\n", "b.js": "one();\n", "c.py": "def two(): return 2\n"})
    assert set(CodeIndex(root).functions) == {"a.one", "c.two"}
    repo({"a.ts": "export function one( {"})
    ix = CodeIndex(root)
    assert "a.one" in ix.functions and ix.unreadable == ["a.ts"]
    monkeypatch.setenv("KEYSTONE_NODE", str(root / "no-node"))
    repo({"new.ts": "export function three() { return 3; }\n"})
    ix = CodeIndex(root)
    assert set(ix.functions) == {"a.one", "c.two"} and "not read" in ix.js_problem
    ix.callers("a.one")
    assert "could not be worked out" in ix.js_problem


def test_hook_and_cli(repo, monkeypatch, capsys):
    root = repo({"billing.ts": TOTAL, "use.ts": "import { roundTotal } from './billing';\nexport const f = () => roundTotal([]);\n"})
    CodeIndex(root)
    repo({"report.js": COPY})
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(root))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"cwd": str(root), "tool_input": {"file_path": str(root / "report.js")}})))
    assert main(["hook"]) == 0
    said = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "report.addUp" in said and "same body as billing.roundTotal" in said
    assert main(["callers", "roundTotal", "--root", str(root)]) == 0
    assert "use.ts:2  use.f" in capsys.readouterr().out
    assert main(["find", "invoice total", "--root", str(root)]) == 0
    assert "used in 1 place" in capsys.readouterr().out


def test_python_projects_never_start_node(tmp_path, monkeypatch):
    monkeypatch.setattr(js_scan, "_run", lambda *a, **k: pytest.fail("Node was started"))
    (tmp_path / "a.py").write_text("def f(): return 1\n")
    assert CodeIndex(tmp_path).callers("a.f") == []


def test_typescript_7_gets_a_useful_message(repo, monkeypatch):
    root = repo({"a.ts": "export function f() { return 1; }\n",
                 "node_modules/typescript/index.js": "exports.version = '7.0.2';\n"})
    monkeypatch.setenv("PATH", os.path.dirname(shutil.which("node")))
    monkeypatch.setenv("npm_config_prefix", str(root / "nothing-global"))
    monkeypatch.delenv("KEYSTONE_TYPESCRIPT", raising=False)
    problem = CodeIndex(root, cache=False).js_problem
    assert "TypeScript 7.0.2 has no compiler API" in problem and "@typescript/typescript6" in problem
    api = root / "node_modules" / "@typescript" / "typescript6"           # next to 7, the compatibility package wins
    api.mkdir(parents=True)
    (api / "index.js").write_text("exports.createProgram = exports.forEachChild = () => { throw new Error('used'); };\n")
    ix = CodeIndex(root, cache=False)
    assert ix.js_problem is None and ix.unreadable == ["a.ts"]            # the stand-in was loaded, and it cannot parse
