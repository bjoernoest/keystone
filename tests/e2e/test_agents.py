"""Agent harness (WP10): the model-driven swarm, recording and replay (UC3-UC5, NFR-3)."""
import asyncio
import json

import pytest

from plumbline.agents.harness import run_agents
from plumbline.agents.llm import AnthropicLLM, RecordingLLM, ReplayLLM, ReplayMismatch
from plumbline.agents.rule import RuleLLM
from plumbline.demo import DEMO_DIR, compare, load_scenario

SCENARIO = load_scenario(DEMO_DIR / "scenario.yaml")


def quiet(_):
    pass


def rule_llm():
    return RuleLLM(SCENARIO)


def run(llm, workdir, order=None, replay=False):
    return asyncio.run(run_agents(llm, workdir=workdir, say=quiet, order_path=order, replay_order=replay))


def test_agents_meet_ground_truth(tmp_path):
    result = run(rule_llm(), tmp_path / "w")
    assert compare(result, SCENARIO["expected"]) == []
    st = result["stats"]
    assert st["tool_errors"] == 0 and st["unresolved_turns"] == 0
    # the Analyst re-planned BEFORE the workers redid anything: redone work carries the new titles
    replan = [i for i, e in enumerate(result["log"]) if e["action"] == "replan"]
    redo = [i for i, e in enumerate(result["log"]) if e["action"] == "redo_task"]
    assert replan and redo and replan[0] < min(redo)
    assert sorted(e["id"] for e in result["log"] if e["action"] == "redo_task") == ["t_dbx_deploy", "t_dbx_schema"]


def test_record_then_replay_is_identical(tmp_path):
    rec, order = tmp_path / "rec.jsonl", tmp_path / "rec.order.json"
    a = run(RecordingLLM(rule_llm(), rec), tmp_path / "a", order)
    assert set(json.loads(order.read_text())["initial"]) >= {"researcher", "worker-1", "worker-2", "analyst"}
    replay = ReplayLLM(rec)
    b = run(replay, tmp_path / "b", order, replay=True)
    assert replay.unused == 0
    assert a["fingerprint"] == b["fingerprint"]
    assert a["log"] == b["log"]
    assert a["stats"] == b["stats"]


def test_replay_detects_a_changed_conversation(tmp_path):
    rec, order = tmp_path / "rec.jsonl", tmp_path / "rec.order.json"
    run(RecordingLLM(rule_llm(), rec), tmp_path / "a", order)
    lines = rec.read_text().splitlines()
    first = json.loads(lines[0])
    first["request_sha256"] = "0" * 64
    rec.write_text("\n".join([json.dumps(first)] + lines[1:]) + "\n")
    with pytest.raises(ReplayMismatch):
        run(ReplayLLM(rec), tmp_path / "b", order, replay=True)


def test_replay_detects_missing_calls(tmp_path):
    rec, order = tmp_path / "rec.jsonl", tmp_path / "rec.order.json"
    run(RecordingLLM(rule_llm(), rec), tmp_path / "a", order)
    rec.write_text("\n".join(rec.read_text().splitlines()[:5]) + "\n")
    with pytest.raises(ReplayMismatch):
        run(ReplayLLM(rec), tmp_path / "b", order, replay=True)


def test_replay_detects_a_changed_interleaving(tmp_path):
    from plumbline.agents.harness import ReplayOrderMismatch, Sequencer

    rec, order = tmp_path / "rec.jsonl", tmp_path / "rec.order.json"
    run(RecordingLLM(rule_llm(), rec), tmp_path / "a", order)
    o = json.loads(order.read_text())
    o["after_change"] = o["after_change"][:5]       # the recording ends before the agents do
    order.write_text(json.dumps(o))
    Sequencer.__init__.__defaults__ = (None, 3.0)                                    # fail fast
    try:
        with pytest.raises((ReplayOrderMismatch, ReplayMismatch)):
            run(ReplayLLM(rec), tmp_path / "b", order, replay=True)
    finally:
        Sequencer.__init__.__defaults__ = (None, 30.0)


def test_agents_actually_run_in_parallel(tmp_path):
    """Model calls overlap: while one agent waits for its model, others keep working."""
    in_flight, peak = 0, 0
    inner = rule_llm()

    class Slow:
        name = "slow-rule"

        async def create(self, **kw):
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0.01)
            in_flight -= 1
            return await inner.create(**kw)

    result = run(Slow(), tmp_path / "p")
    assert compare(result, SCENARIO["expected"]) == []
    assert peak >= 2


def test_read_file_cannot_escape_the_project(tmp_path):
    from plumbline.agents.harness import Swarm

    class R:
        workdir = tmp_path

    sw = Swarm.__new__(Swarm)
    sw.run = R()
    (tmp_path / "ok.md").write_text("fine")
    assert sw._local("read_file", {"path": "ok.md"}) == ("fine", False)
    out, err = sw._local("read_file", {"path": "../../etc/passwd"})
    assert err and "outside" in out


def test_live_client_sends_documented_parameters(monkeypatch):
    """No API call: checks the request the live client would send."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-used")
    llm = AnthropicLLM()
    seen = {}

    class FakeResp:
        def to_dict(self):
            return {"content": [], "stop_reason": "end_turn"}

    async def fake_create(**kwargs):
        seen.update(kwargs)
        return FakeResp()

    monkeypatch.setattr(llm.client.beta.messages, "create", fake_create)
    asyncio.run(llm.create(agent="a", system="s", tools=[], messages=[{"role": "user", "content": "hi"}]))
    assert seen["model"] == "claude-opus-5-5"
    assert seen["output_config"] == {"effort": "medium"}
    assert seen["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in seen["betas"]
    assert "thinking" not in seen and "tool_choice" not in seen


def test_mock_demo_is_narrated_and_meets_ground_truth(tmp_path):
    from plumbline.agents.mock import MockLLM

    events = []
    result = asyncio.run(run_agents(MockLLM(SCENARIO, pace=0), workdir=tmp_path / "m", say=quiet,
                                    trace=lambda a, k, t: events.append((a, k, t))))
    assert compare(result, SCENARIO["expected"]) == []
    says = [t for a, k, t in events if k == "says"]
    assert any("Source-Available License" in t for t in says)               # quotes what changed
    assert any("graphly-values.yaml" in t for t in says)                    # realistic redo deliverable
    # the Analyst retitles before replacing the decision, so no one starts on an old description
    gets = [(a, t) for a, k, t in events if k == "gets" and t.startswith("redo_task")]
    assert gets and all("Graphly" in t for _, t in gets)


def test_live_viewer_is_served_during_the_run(tmp_path):
    import socket
    import urllib.request

    from plumbline.agents.mock import MockLLM

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    seen = {}

    async def peek(result):
        loop = asyncio.get_running_loop()
        get = lambda path: urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5).read()  # noqa: E731
        seen["page"] = (await loop.run_in_executor(None, get, "/viewer")).decode()
        seen["export"] = json.loads(await loop.run_in_executor(None, get, "/export.json"))

    result = asyncio.run(run_agents(MockLLM(SCENARIO, pace=0), workdir=tmp_path / "s", say=quiet,
                                    serve_port=port, after_run=peek))
    assert compare(result, SCENARIO["expected"]) == []
    assert "<title>Plumbline graph</title>" in seen["page"]
    assert any(n["label"] == "Note" for n in seen["export"]["nodes"])
