"""CLI (FR-I2): commands run against a real store file."""
import json

import pytest

from plumbline.cli import EXIT_LOCKED, main


@pytest.fixture
def cli(tmp_path, capsys):
    store = str(tmp_path / "cli.rl")

    def run(*argv, expect=0):
        code = main(["--store", store, "--root", str(tmp_path), *argv])
        out = capsys.readouterr()
        assert code == expect, out.err
        return out.out
    return run


def j(out):
    return json.loads(out)


def test_solo_flow(cli, tmp_path):
    (tmp_path / "auth.py").write_text("AUTH = 'jwt'")
    cli("init")
    fid = j(cli("--json", "remember", "Auth uses JWT", "--from", "auth.py"))["id"]
    assert "JWT" in cli("recall", "JWT")
    assert "unchanged" in cli("check")
    (tmp_path / "auth.py").write_text("AUTH = 'session-cookie'")
    out = cli("check")
    assert "1 source(s) changed" in out and fid in out
    assert "STALE" in cli("recall", "JWT")
    cli("check", "--fail-on-stale", expect=1)
    assert "contradicted" in cli("verify", fid, "--false")
    assert "auth.py" in cli("why", fid)


def test_coordination_flow(cli):
    a = j(cli("--json", "assume", "DBX stays open source"))["id"]
    d = j(cli("--json", "decide", "Recommend DBX", "--rests-on", a))["id"]
    t = j(cli("--json", "add-task", "Write config", "--implements", d))["id"]
    assert a in cli("riskiest")
    step = j(cli("--json", "next", "--agent", "w1"))
    assert step["action"] == "verify" and step["id"] == a
    cli("verify", a, "--true")
    step = j(cli("--json", "next", "--agent", "w1"))
    assert step["id"] == t
    cli("complete", t, "--agent", "w1", "--output", "config.yaml written")
    f = j(cli("--json", "remember", "DBX went source-available", "--user", "vendor blog"))["id"]
    out = cli("contradict", f, a)
    assert t in out and d in out
    assert "reopened=1" in cli("status")


def test_unknown_id_is_a_clean_error(cli, capsys):
    cli("why", "f-404", expect=2)


def test_locked_store_gives_exit_code(tmp_path, capsys):
    from plumbline import Plumbline

    store = str(tmp_path / "held.rl")
    holder = Plumbline(store)
    try:
        import subprocess
        import sys
        p = subprocess.run([sys.executable, "-m", "plumbline.cli", "--store", store, "status"],
                           capture_output=True, text=True)
        assert p.returncode == EXIT_LOCKED and "held by another process" in p.stderr
    finally:
        holder.close()


def test_export_writes_json(cli, tmp_path):
    cli("assume", "x")
    out_file = tmp_path / "g.json"
    cli("export", "-o", str(out_file))
    data = json.loads(out_file.read_text())
    assert data["nodes"][0]["label"] == "Assumption"


def test_notes_notices_release_retitle(cli):
    a = j(cli("--json", "assume", "DBX stays open source"))["id"]
    d = j(cli("--json", "decide", "Use DBX", "--rests-on", a))["id"]
    t = j(cli("--json", "add-task", "Write config", "--implements", d))["id"]
    cli("verify", a, "--true")
    assert j(cli("--json", "next", "--agent", "w1"))["id"] == t
    cli("release", t, "--agent", "w1", "--note", "half done")
    assert "Note" in cli("note", t, "check the replicas", "--agent", "lead")
    step = j(cli("--json", "next", "--agent", "w2"))
    assert [n["text"] for n in step["context"]["notes"]] == ["half done", "check the replicas"]
    f = j(cli("--json", "remember", "DBX went BSL", "--user", "blog"))["id"]
    cli("contradict", f, a)
    assert "[reopened] STOP" in cli("notices", "--agent", "w2", "--peek")
    assert "STOP" in cli("notices", "--agent", "w2")
    assert cli("notices", "--agent", "w2").strip() == "No unread notices."
    assert "session" in cli("retitle", t, "Write session config")
    assert "Decision" in cli("recall", "DBX", "--kind", "Decision")


def test_audit_command(cli, tmp_path):
    (tmp_path / "a.md").write_text("v1")
    fid = j(cli("--json", "remember", "A is v1", "--from", "a.md"))["id"]
    out = j(cli("--json", "audit"))
    assert out["clean"] is True and out["counts"]["missing_sources"] == 0
    (tmp_path / "a.md").write_text("v2")
    cli("check")
    out = j(cli("--json", "audit"))
    assert out["clean"] is False and out["counts"]["stale"] == 1
    assert out["beliefs"][0]["id"] == fid
    assert "stale" in cli("audit")
