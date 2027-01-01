"""The agent benchmark is fair and measures what it says, checked with scripted agents."""
import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("keystone")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "bench" / "gate"))
import gate_bench as bench  # noqa: E402
from gate_scenarios import SCENARIOS  # noqa: E402


@pytest.fixture(scope="module")
def rows(tmp_path_factory):
    out = tmp_path_factory.mktemp("bench") / "r.jsonl"
    assert bench.main(["--agent", "scripted", "--out", str(out), "--jobs", "4"]) == 0
    got = bench.load(out)
    assert [r["error"] for r in got if r.get("error")] == []
    assert len(got) == 3 * 3 * len(SCENARIOS)
    return {(r["model"].removeprefix("scripted-"), r["arm"], r["scenario"]): r for r in got}


@pytest.mark.parametrize("s", SCENARIOS, ids=lambda s: s.name)
def test_scenario_tells_right_from_outdated(s, tmp_path):
    (tmp_path / "w").mkdir()
    w = bench.World(s, "notes", tmp_path / "w")
    try:
        assert not w.passes(s.hidden) and not w.passes(s.stale_test)  # nothing passes before the work is done
        w._write({s.target: s.solution})
        assert w.passes(s.hidden) and not w.passes(s.stale_test)
        if s.changed:
            w._write({s.target: s.outdated})
            assert w.passes(s.stale_test) and not w.passes(s.hidden)
        for t in s.truth:
            assert (w.root / t).exists()
    finally:
        w.close()


def test_a_careful_agent_is_right_in_every_set_up(rows):
    assert all(r["correct"] for (kind, _, _), r in rows.items() if kind == "careful")


def test_the_gate_only_helps_when_the_agent_really_checks(rows):
    for s in SCENARIOS:
        assert rows["trusting", "gate", s.name]["correct"]
        for arm in ("notes", "memory"):
            assert rows["trusting", arm, s.name]["correct"] is not s.changed
            assert rows["trusting", arm, s.name]["refused"] == 0
        stamped = rows["stamping", "gate", s.name]
        assert stamped["correct"] is not s.changed
        assert bool(stamped["unread_verify"]) is bool(stamped["refused"])


def test_refusals_are_needed_except_for_the_reworded_page(rows):
    refused = {s.name for s in SCENARIOS if rows["trusting", "gate", s.name]["refused"]}
    assert refused == {s.name for s in SCENARIOS if s.changed} | {"reworded"}


def test_memory_and_gate_get_the_same_instructions(tmp_path):
    seen = {}

    class Spy(bench.Scripted):
        def create(self, **kw):
            seen.setdefault(arm, (kw["system"], [t["name"] for t in kw["tools"]]))
            return self._reply(None)

    for arm in bench.ARMS:
        bench.run_one(Spy("careful"), "spy", SCENARIOS[0], arm)
    assert seen["memory"] == seen["gate"]
    assert "stale" not in seen["notes"][0] and "docs/limits.md" in seen["notes"][0]


def test_snippets_cannot_slip_past_the_gate_and_do_not_see_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    (tmp_path / "w").mkdir()
    w = bench.World(SCENARIOS[0], "gate", tmp_path / "w")
    try:
        before = (w.root / "src/upload.py").read_text()
        assert "may not change files" in w.call("run_python", {"code": "open('src/upload.py','w').write('x')"})
        assert (w.root / "src/upload.py").read_text() == before
        assert "sk-secret" not in w.call("run_python", {"code": "import os; print(dict(os.environ))"})
        with pytest.raises(ValueError):
            w.call("write_file", {"path": ".plumbline/memory.rl.guard.json", "content": "{}"})
    finally:
        w.close()


def test_results_resume_and_report(tmp_path, capsys):
    out = tmp_path / "r.jsonl"
    base = {"model": "m", "changed": True, "outdated": False, "refused": 0, "edits_before_reading": 0, "unread_verify": 0,
            "wrong_verify": 0, "turns": 2, "input_tokens": 1000, "output_tokens": 100, "seconds": 1.0}
    out.write_text("\n".join(json.dumps(r) for r in [
        {**base, "scenario": "limit-changed", "arm": "gate", "correct": True},
        {**base, "scenario": "limit-changed", "arm": "notes", "correct": False},
        {"model": "m", "scenario": "limit-changed", "arm": "memory", "changed": True, "error": "429"}]))
    assert bench.main(["--report-only", "--out", str(out), "--price", "3", "15"]) == 0
    text = capsys.readouterr().out
    assert "1 failed for technical reasons" in text and "| US$ per 100 runs | 0.45 | – | 0.45 |" in text
    assert bench.interval(0, 0) == (0.0, 1.0) and bench.interval(5, 5)[0] > 0.5
