import subprocess
import sys
from pathlib import Path

import pytest

DEMO = Path(__file__).resolve().parents[1] / "demo" / "langgraph_upgrade" / "run.py"


def test_langgraph_upgrade_demo(tmp_path):
    if not list((DEMO.parent / ".wheels").glob("*/*.whl")):
        pytest.skip("wheels not cached (needs network)")
    root = Path(__file__).resolve().parents[1]
    env = {"PYTHONPATH": f"{root}:{root}/keystone-project:{root}/foreman-project", "PATH": "/usr/bin:/bin"}
    out = subprocess.run([sys.executable, str(DEMO)], capture_output=True, text=True, env=env)
    assert out.returncode == 0, out.stderr
    assert "gate -> REPLAN" in out.stdout
    assert "a:cfg    PASS" in out.stdout and "a:py     FAIL" in out.stdout


def test_dashboard_builds(tmp_path):
    if not list((DEMO.parent / ".wheels").glob("*/*.whl")):
        pytest.skip("wheels not cached (needs network)")
    root = Path(__file__).resolve().parents[1]
    env = {"PYTHONPATH": f"{root}:{root}/keystone-project:{root}/foreman-project", "PATH": "/usr/bin:/bin"}
    out = tmp_path / "d.html"
    run = subprocess.run([sys.executable, str(root / "demo" / "dashboard.py"), "-o", str(out)],
                         capture_output=True, text=True, env=env)
    assert run.returncode == 0, run.stderr
    html = out.read_text()
    assert '"REPLAN"' in html.upper() and "/*__DATA__*/" not in html


def test_live_server_state(monkeypatch):
    if not list((DEMO.parent / ".wheels").glob("*/*.whl")):
        pytest.skip("wheels not cached (needs network)")
    root = str(DEMO.parents[2])
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p not in (root, "")])
    for m in [m for m in sys.modules if m == "keystone" or m.startswith("keystone.")]:
        monkeypatch.delitem(sys.modules, m)
    monkeypatch.syspath_prepend(str(DEMO.parents[1]))
    import live

    s = live.Live()
    assert s.state()["phases"][0]["foreman"]["gate"]["route"] == "verify"
    s.upgrade()
    assert s.run_check("react", "agent") is False
    assert s.state()["phases"][0]["foreman"]["gate"]["route"] == "replan"
    assert any(e["kind"] == "keystone" for e in s.events)


def test_llm_agent_is_steered_by_the_gate(monkeypatch):
    """A scripted client stands in for the model: the tool loop, the gate and the checks are real."""
    from types import SimpleNamespace as N

    if not list((DEMO.parent / ".wheels").glob("*/*.whl")):
        pytest.skip("wheels not cached (needs network)")
    root = str(DEMO.parents[2])
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p not in (root, "")])
    for m in [m for m in sys.modules if m == "keystone" or m.startswith("keystone.")]:
        monkeypatch.delitem(sys.modules, m)
    monkeypatch.syspath_prepend(str(DEMO.parents[1]))
    import live
    import llm_agent

    fixed = ("from langchain.agents import create_agent\nfrom langgraph.graph import StateGraph\n\n\n"
             "def build_agent(model, tools):\n    return create_agent(model, tools, system_prompt='x')\n\n\n"
             "def build_workflow(state, config):\n    return StateGraph(state, context_schema=config)\n")
    write = ("write_file", {"path": "app/agent.py", "content": fixed})
    script = iter([write, ("run_check", {"check": "react"}), ("run_check", {"check": "cfg"}),
                   write, ("run_check", {"check": "react"}), ("run_check", {"check": "cfg"})])
    out: list[str] = []

    class Client:
        messages = property(lambda self: self)

        def create(self, **_):
            step = next(script, None)
            if step is None:
                return N(content=[N(type="text", text="done")])
            return N(content=[N(type="tool_use", id=str(len(out)), name=step[0], input=step[1])])

    real = llm_agent.tool_result
    monkeypatch.setattr(llm_agent, "tool_result", lambda *a: out.append(real(*a)) or out[-1])
    s = live.Live()
    s.upgrade(llm=True)
    ws = s.workspace
    s.checks["c:react"] = ("app", lambda site: ws.snippet(llm_agent.APP_BUILD_AGENT))
    s.checks["c:cfg"] = ("app", lambda site: ws.snippet(llm_agent.APP_BUILD_WORKFLOW))
    llm_agent.run(s, client=Client(), model="x", no_hints=True)
    assert any(e["kind"] == "foreman" and "refused a write" in e["text"] for e in s.events)  # and the refusal is in the feed
    assert out[0].startswith("REFUSED") and "VERIFY" in out[0]  # the gate blocks editing before verification
    assert out[1].startswith("FAIL") and out[2].startswith("FAIL")  # the old code breaks on 1.0
    assert out[3].startswith("wrote")  # and once the gate allows it, the edit lands
    assert out[4].startswith("PASS") and out[5].startswith("PASS")  # the fixed app passes the real checks


def test_live_migrate_scenario_ends_at_act(monkeypatch):
    if not list((DEMO.parent / ".wheels").glob("*/*.whl")):
        pytest.skip("wheels not cached (needs network)")
    root = str(DEMO.parents[2])
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p not in (root, "")])
    for m in [m for m in sys.modules if m == "keystone" or m.startswith("keystone.")]:
        monkeypatch.delitem(sys.modules, m)
    monkeypatch.syspath_prepend(str(DEMO.parents[1]))
    import live

    s = live.Migrate()
    assert set(s.state()["meta"]["beliefs"]) == {"agent.py", "graph.py", "review.py", "tools.py"}
    s.agent()
    assert s.state()["phases"][0]["foreman"]["gate"]["route"] == "act"
