"""Solo mode (UC1, UC2, FR-I4): the session-start hook flags stale memory before the agent answers."""
import os
import subprocess
import sys

from plumbline import Plumbline
from plumbline.solo import HOOK, run_solo


def quiet(_):
    pass


def test_solo_demo(tmp_path):
    res = run_solo(tmp_path / "repo", say=quiet)
    assert set(res["flagged"]) == set(res["contradicted"])            # both auth facts caught
    assert res["untouched"] == "unverified"                           # the user-sourced preference is untouched
    assert "JWT" in res["plain_answer"] and "session" in res["plumbline_answer"]
    assert "now stale" in res["hook_output"] and "src/auth.py" in res["hook_output"]


def hook(cwd, store):
    env = {**os.environ, "PLUMBLINE_STORE": str(store), "PLUMBLINE_BIN": f"{sys.executable} -m plumbline.cli"}
    return subprocess.run(["bash", str(HOOK)], cwd=cwd, env=env, capture_output=True, text=True, timeout=120)


def test_hook_is_silent_without_a_store(tmp_path):
    p = hook(tmp_path, tmp_path / "none.rl")
    assert p.returncode == 0 and p.stdout == ""


def test_hook_when_server_holds_the_store(tmp_path):
    store = tmp_path / "m.rl"
    holder = Plumbline(str(store))
    try:
        p = hook(tmp_path, store)
    finally:
        holder.close()
    assert p.returncode == 0 and "call the plumbline `check` tool" in p.stdout


def test_hook_reports_up_to_date_memory(tmp_path):
    (tmp_path / "a.md").write_text("x")
    store = tmp_path / "m.rl"
    rx = Plumbline(str(store), root=tmp_path)
    rx.remember("a is x", [rx.file("a.md")])
    rx.close()
    p = hook(tmp_path, store)
    assert "All sources unchanged." in p.stdout and "Stale memories" not in p.stdout
