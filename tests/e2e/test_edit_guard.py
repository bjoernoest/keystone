"""The Claude Code PreToolUse hook: only edits to files that depend on a weak belief are refused."""
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from plumbline import Plumbline, PlumblineError, guard

REPO = Path(__file__).resolve().parents[2]
HOOK = REPO / "skill" / "hooks" / "pre-edit.py"


class Project:
    def __init__(self, root: Path):
        self.root = root
        (root / ".plumbline").mkdir(parents=True)
        self.rx = Plumbline(str(root / ".plumbline" / "memory.rl"), root=root)

    def write(self, name, text):
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return name

    def edit(self, name, tool="Edit", cwd=None, key="file_path"):
        """What the hook answers: None when it stays silent, else the reason or the warning."""
        guard.write(self.rx)
        return ask(self.root, name, tool, cwd, key)


def ask(root, name, tool="Edit", cwd=None, key="file_path"):
    call = {"hook_event_name": "PreToolUse", "tool_name": tool, "cwd": str(cwd or root),
            "tool_input": {key: str(name if Path(name).is_absolute() else Path(cwd or root) / name)}}
    r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(call), capture_output=True, text=True,
                       env={**os.environ, "CLAUDE_PROJECT_DIR": str(root), "PLUMBLINE_STORE": ""}, timeout=30)
    assert r.returncode == 0, r.stderr
    if not r.stdout.strip():
        return None
    out = json.loads(r.stdout)
    if "systemMessage" in out:
        return out["systemMessage"]
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    return out["hookSpecificOutput"]["permissionDecisionReason"]


@pytest.fixture
def pr(tmp_path):
    p = Project(tmp_path / "repo")
    yield p
    p.rx.close()


def auth(p):
    """fact (spec.md) <- assumption <- decision (src/auth/) <- task (migrations/*.sql)"""
    p.write("spec.md", "Sessions last 8 hours.")
    f = p.rx.remember("sessions last 8h", [p.rx.file("spec.md")])
    a = p.rx.assume("8h is the limit", [f])
    d = p.rx.decide("Use short tokens", [a], affects=["./src/auth/"])
    t = p.rx.add_task("Migrate", d, affects=["migrations/*.sql"])
    return f, a, d, t


def test_only_dependent_files_wait_for_the_check(pr):
    f, a, d, t = auth(pr)
    assert pr.edit("src/auth/token.py") is None                      # one honest source is enough
    pr.write("spec.md", "Sessions last 1 hour.")
    pr.rx.check()
    why = pr.edit("src/auth/deep/token.py")
    assert f'verify(id="{f}"' in why and "spec.md" in why and d in why
    assert f'verify(id="{a}"' not in why                             # verifying the fact restores the rest
    assert pr.edit("migrations/001.sql", "Write") is not None
    for free in ("src/other.py", "src/auth.py", "migrations/old/001.sql", "README.md", "/etc/hosts"):
        assert pr.edit(free) is None, free
    pr.rx.verify(f, True)
    assert pr.edit("src/auth/token.py") is None and pr.edit("migrations/001.sql") is None


def test_invalid_decision_blocks_until_replaced_and_hands_over_its_files(pr):
    f, a, d, t = auth(pr)
    pr.rx.verify(a, False)
    assert f'supersedes="{d}"' in pr.edit("src/auth/token.py")
    assert f'supersedes="{d}"' in pr.edit("migrations/001.sql")
    new = pr.rx.decide("Use sessions", [pr.rx.assume("sessions are fine", [pr.rx.remember("x", [pr.rx.user("y")])])],
                       supersedes=d)
    assert pr.rx.get(new)["affects"] == ["src/auth/"]
    assert pr.edit("src/auth/token.py") is None and pr.edit("migrations/001.sql") is None


def test_belief_known_to_be_wrong_does_not_lock_its_own_file(pr):
    pr.write("src/auth.py", "JWT")
    f = pr.rx.remember("auth is JWT", [pr.rx.file("src/auth.py")])
    pr.rx.affects(f, ["src/auth.py"])
    pr.write("src/auth.py", "cookies")
    pr.rx.check()
    assert pr.edit("src/auth.py")
    pr.rx.verify(f, False)
    assert pr.edit("src/auth.py") is None


def test_copies_of_one_source_block_an_unverified_assumption(pr):
    pytest.importorskip("keystone")
    pr.write("a.md", "DBX is fast.")
    pr.write("copy.md", "DBX is fast.")
    a = pr.rx.assume("DBX is fast", [pr.rx.remember("fast", [pr.rx.file("a.md")]),
                                     pr.rx.remember("quick", [pr.rx.file("copy.md")])], affects=["db.py"])
    assert "one origin" in pr.edit("db.py")
    pr.rx.verify(a, True)
    assert pr.edit("db.py") is None
    b = pr.rx.assume("nobody looked", affects=["x.py"])
    assert b in pr.edit("x.py")


def test_paths_tools_and_worktrees(pr, tmp_path):
    f, *_ = auth(pr)
    pr.write("spec.md", "changed")
    pr.rx.check()
    assert pr.edit("src/auth/n.ipynb", "NotebookEdit", key="notebook_path")
    (pr.root / "src" / "auth").mkdir(parents=True)
    assert pr.edit("auth/token.py", cwd=pr.root / "src")             # relative to where the agent is
    (tmp_path / "link").symlink_to(pr.root / "src" / "auth")
    assert pr.edit(tmp_path / "link" / "token.py")
    tree = tmp_path / "worktree"
    tree.mkdir()
    (tree / ".git").write_text("gitdir: elsewhere")
    assert pr.edit("src/auth/token.py", cwd=tree)
    assert pr.edit("src/x.py", cwd=tree) is None


def test_no_guard_file_until_something_is_declared_and_no_lockout_when_broken(pr):
    pr.rx.assume("x")
    assert pr.edit("a.py") is None
    path = guard.guard_path(pr.rx.store.path)
    assert not path.exists()
    a = pr.rx.assume("y", affects=["a.py"])
    assert pr.edit(path) and "itself" in pr.edit(path)               # the agent cannot clear its own block
    pr.rx.affects(a, [])
    assert pr.edit("a.py") is None and json.loads(path.read_text())["blocks"] == []
    for broken in ("{", "[]", '{"root": "..", "blocks": [1]}'):
        path.write_text(broken)
        assert "not being checked" in ask(pr.root, "a.py")


def test_bad_patterns_are_refused(pr):
    for bad in ("/abs.py", "../out.py", "a/../../b", "C:/x.py", " "):
        with pytest.raises(PlumblineError):
            pr.rx.assume("x", affects=[bad])
    with pytest.raises(PlumblineError):
        pr.rx.affects("f-404", ["a.py"])


@pytest.mark.parametrize("pattern,name,match", [
    ("src/**/x.py", "src/x.py", True), ("src/**/x.py", "src/a/b/x.py", True), ("src/**", "src/a/b", True),
    ("**/*.sql", "a.sql", True), ("*.py", "a/b.py", False), ("a?.py", "ab.py", True), ("a.py", "axpy", False),
    ("src/auth", "src/auth/x.py", False), ("we(ird)[1].py", "we(ird)[1].py", True),
])
def test_patterns(pattern, name, match):
    import importlib.util

    spec = importlib.util.spec_from_file_location("pre_edit", HOOK)
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    assert bool(hook.pattern(pattern).fullmatch(name)) is match


def test_hook_follows_a_running_server(tmp_path):
    """The real setup: the server holds the store, the hook runs next to it."""
    from mcp import Client, StdioServerParameters

    root = tmp_path / "repo"
    (root / ".plumbline").mkdir(parents=True)
    (root / "spec.md").write_text("Sessions last 8 hours.")
    server = StdioServerParameters(command=sys.executable, cwd=str(root), args=[
        "-m", "plumbline.cli", "--store", ".plumbline/memory.rl", "--root", ".", "serve-mcp"])

    async def go():
        async with Client(server) as c:
            async def call(name, **args):
                r = await c.call_tool(name, args)
                assert not r.is_error, r.content
                return r.structured_content
            f = (await call("remember", text="8h", files=["spec.md"]))["id"]
            await call("assume", text="limit", supported_by=[f], affects=["src/auth.py"])
            assert ask(root, "src/auth.py") is None
            (root / "spec.md").write_text("Sessions last 1 hour.")
            await call("check")
            assert f in ask(root, "src/auth.py") and ask(root, "src/other.py") is None
            await call("verify", id=f, still_true=True)
            assert ask(root, "src/auth.py") is None
    asyncio.run(go())


def test_cli_and_example_settings(pr, capsys):
    from plumbline.cli import main

    pr.rx.close()
    store = pr.rx.store.path
    base = ["--store", store, "--root", str(pr.root)]
    pr.write("s.md", "one")
    assert main([*base, "remember", "one", "--from", "s.md"]) == 0
    assert main([*base, "assume", "x", "--supported-by", "f-1", "--affects", "a.py", "--affects", "b/"]) == 0
    capsys.readouterr()
    assert main([*base, "guard"]) == 0 and "No files are blocked" in capsys.readouterr().out
    pr.write("s.md", "two")
    main([*base, "check"])
    capsys.readouterr()
    assert main([*base, "guard"]) == 0 and "a.py, b/" in capsys.readouterr().out
    assert "f-1" in ask(pr.root, "b/c.py")
    hooks = json.loads((REPO / "skill" / "claude-settings.example.json").read_text())["hooks"]
    assert HOOK.name in hooks["PreToolUse"][0]["hooks"][0]["command"]
