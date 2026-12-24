import io
import json
import subprocess
import textwrap

import pytest

from keystone import blast_radius
from keystone.cli import main
from keystone.code_index import CodeIndex, scan_source, words
from keystone.ingest_repo import ingest_repo


@pytest.fixture
def repo(tmp_path):
    def write(**files):
        for name, text in files.items():
            p = tmp_path / (name.replace("__", "/") + ".py")
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(textwrap.dedent(text))
        return tmp_path
    return write


def _uses(index, name):
    [f] = index.lookup(name)
    return {(u.caller, u.certain) for u in index.callers(f.id)}


STORE = """
    class Base:
        def close(self): return 1
    class Store(Base):
        def __init__(self): self.log = Log()
        def save(self, x): return self.log.add(x)
        def me(self) -> "Store": return self
    class Log:
        def add(self, x): return x
    def make() -> Store: return Store()
"""


def test_method_calls_are_followed_to_their_class(repo):
    root = repo(store=STORE, app="""
        from store import Store, make
        import store as st
        def assigned():
            s = Store(); s.save(1)
        def annotated(s: Store | None): s.save(1)
        def quoted(s: "st.Store"): s.save(1)
        def returned(): make().save(1)
        def chained(): st.make().me().save(1)
        def context():
            with Store() as s: s.save(1)
        def inherited(s: Store): s.close()
        def unknown(s): s.save(1)
        def text(): " ".join([]); open("f").close()
        def replaced(s: Store):
            s = other(); s.save(1)
        def passed(): return map(make, [])
    """)
    ix = CodeIndex(root, cache=False)
    sure = {"app.assigned", "app.annotated", "app.quoted", "app.returned", "app.chained", "app.context"}
    assert _uses(ix, "Store.save") == {(c, True) for c in sure} | {("app.unknown", False), ("app.replaced", False)}
    assert _uses(ix, "Base.close") == {("app.inherited", True)}
    assert _uses(ix, "Log.add") == {("store.Store.save", True)}
    assert {k: c for k, c in _uses(ix, "store.make")} == {f"app.{n}": True for n in ("returned", "chained", "passed")}
    assert ("app.assigned", True) in _uses(ix, "Store.__init__")


def test_imports_through_packages_with_and_without_init(repo):
    root = repo(pkg____init__="from .impl import work\n", pkg__impl="def work(): return 1\n",
                src__bare__tool="def go(): return 1\n",
                a="from pkg import work\ndef f(): work()\n",
                b="from bare.tool import go\ndef f(): go()\n",
                c="import pkg.impl\ndef f(): pkg.impl.work()\n")
    (root / "pkg____init__.py").unlink(missing_ok=True)
    (root / "pkg" / "__init__.py").write_text("from .impl import work\n")
    ix = CodeIndex(root, cache=False)
    assert _uses(ix, "pkg.impl.work") == {("a.f", True), ("c.f", True)}
    assert _uses(ix, "go") == {("b.f", True)}


def test_shadowed_names_and_decorators(repo):
    root = repo(m="""
        def load(): return 1
        def deco(f): return f
        def shadow(load): return load()
        @deco
        def outer():
            def load(): return 2
            return load()
        class A:
            @property
            def size(self): return 1
        def reads(a: A): return a.size
        def guess(a): return a.size
        LAZY = {"x": load}
    """)
    ix = CodeIndex(root, cache=False)
    assert _uses(ix, "m.load") == {("m", True)}
    assert _uses(ix, "m.deco") == {("m", True)}
    assert _uses(ix, "A.size") == {("m.reads", True), ("m.guess", False)}


TOTAL = """
    def round_total(amounts, places=2):
        \"\"\"Round the total of an invoice.\"\"\"
        total = 0
        for amount in amounts:
            if amount is not None:
                total += amount
        return round(total, places)
"""
COPY = """
    def add_up(values, digits=2):
        result = 0
        for v in values:
            if v is not None:
                result += v
        return round(result, digits)
"""


def test_find_and_duplicates(repo):
    root = repo(billing=TOTAL, report=COPY, near=COPY.replace("add_up", "sum_up").replace("round(result, digits)", "round(result, 3)"),
                other="def parse(path):\n    with open(path) as f:\n        return [x.split(',') for x in f if x.strip() and x[0] != '#']\n",
                tiny_a="def a(x): return x + 1\n", tiny_b="def b(y): return y + 1\n")
    ix = CodeIndex(root, cache=False)
    assert ix.find("rounding invoice totals")[0].function.id == "billing.round_total"
    assert ix.find("zebra") == [] and ix.find("the") == []
    [group] = ix.duplicates()
    assert [f.id for f in group["functions"]] == ["billing.round_total", "near.sum_up", "report.add_up"]
    assert not group["identical"]
    assert [(m.function.id, m.why) for m in ix.similar("report.add_up")] == [("billing.round_total", "identical"), ("near.sum_up", "similar")]


def test_words():
    assert words("roundInvoiceTotals") == words("round_invoice_total")
    assert words("HTTPServer") == words("http server")


def test_cache_follows_edits_and_survives_damage(repo):
    root = repo(a="def one(): return 1\n")
    CodeIndex(root)
    assert (root / ".keystone" / ".gitignore").read_text() == "*\n"
    repo(a="def one(): return 1\ndef two(): return one()\n", b="def three(): return 3\n")
    assert set(CodeIndex(root).functions) == {"a.one", "a.two", "b.three"}
    (root / "b.py").unlink()
    (root / "a.py").write_text("def one(: broken")
    ix = CodeIndex(root)
    assert set(ix.functions) == {"a.one", "a.two"} and ix.unreadable == ["a.py"]
    ix.cache_path.write_text("{")
    assert CodeIndex(root).functions == {}
    fresh = json.loads(json.dumps(scan_source(textwrap.dedent(STORE))))
    assert fresh["classes"]["Store"]["bases"] == ["Base"]


# ------------------------------------------------------------------ hook
def _hook(root, name, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(root))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"cwd": str(root), "tool_name": "Write", "tool_input": {"file_path": str(root / name)}})))
    capsys.readouterr()
    assert main(["hook"]) == 0
    out = capsys.readouterr().out
    if not out:
        return None
    data = json.loads(out)
    assert set(data) == {"hookSpecificOutput"} and data["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    return data["hookSpecificOutput"]["additionalContext"]


def test_hook_warns_once_about_a_new_copy(repo, monkeypatch, capsys):
    root = repo(billing=TOTAL, use="from billing import round_total\ndef f(): return round_total([])\n")
    CodeIndex(root)
    repo(report=COPY)
    said = _hook(root, "report.py", monkeypatch, capsys)
    assert "report.add_up" in said and "same body as billing.round_total" in said and "used in 1 place)" in said
    repo(report=COPY + "\n    X = 1\n")
    assert _hook(root, "report.py", monkeypatch, capsys) is None


def test_hook_notices_names_and_stays_quiet_otherwise(repo, monkeypatch, capsys):
    root = repo(billing=TOTAL, use="def f(): return 1\n")
    CodeIndex(root)
    repo(report="def round_totals(rows, n): return sum(rows, n)\n")
    assert "nearly the same name" in _hook(root, "report.py", monkeypatch, capsys)
    repo(fresh="def send_mail(to, text): return (to, text)\n", tests__test_x=COPY)
    assert _hook(root, "fresh.py", monkeypatch, capsys) is None
    assert _hook(root, "tests/test_x.py", monkeypatch, capsys) is None
    (root / "notes.md").write_text("x")
    assert _hook(root, "notes.md", monkeypatch, capsys) is None


def test_hook_first_run_compares_with_the_last_commit(repo, monkeypatch, capsys):
    root = repo(billing=TOTAL, report=COPY)
    assert _hook(root, "report.py", monkeypatch, capsys) is None      # no history: do not guess
    (root / ".keystone" / "functions.json").unlink()

    def git(*a):
        subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.org", *a], check=True, capture_output=True)
    git("init")
    git("add", "billing.py")
    git("commit", "-m", "x")
    assert "report.add_up" in _hook(root, "report.py", monkeypatch, capsys)


# ------------------------------------------------------------------ CLI and graph
def test_cli(repo, capsys):
    root = str(repo(billing=TOTAL, report=COPY, use="from billing import round_total\ndef f(): return round_total([])\n"))
    assert main(["find", "invoice", "total", "--root", root]) == 0
    assert "billing.round_total(amounts, places=2)" in capsys.readouterr().out
    assert main(["callers", "round_total", "--root", root]) == 0
    assert "use.py:2  use.f" in capsys.readouterr().out
    assert main(["callers", "nope", "--root", root]) == 1
    assert main(["duplicates", "--root", root]) == 0
    assert "identical:" in capsys.readouterr().out
    assert main(["--json", "callers", "round_total", "--root", root]) == 0
    assert json.loads(capsys.readouterr().out)[0]["uses"][0]["certain"] is True


def test_blast_radius_follows_method_calls_and_reports_the_rest(repo, tmp_path, capsys):
    root = repo(store=STORE, app="""
        from store import Store
        def sure():
            s = Store(); s.save(1)
        def maybe(s): s.save(1)
    """, run="""
        from app import sure
        if __name__ == "__main__":
            sure()
    """)
    g = ingest_repo(root)
    try:
        assert "ep:main:run" in blast_radius(g, "fn:store.Store.save").targets
        assert ("fn:app.maybe", "fn:store.Store.save") in {(e["src"], e["dst"]) for e in g.edges("MAY_CALL")}
        assert "fn:app.maybe" not in blast_radius(g, "fn:store.Store.save").reachable
    finally:
        g.close()
    rl = str(tmp_path / "g.rl")
    assert main(["--store", rl, "ingest-repo", str(root)]) == 0
    capsys.readouterr()
    assert main(["--store", rl, "blast", "fn:store.Store.save"]) == 0
    assert "not counted: 1 more may call" in capsys.readouterr().out
