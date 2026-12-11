import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace as N

import pytest

LG = Path(__file__).resolve().parents[1] / "demo" / "langgraph_upgrade"


@pytest.fixture(autouse=True)
def clean_path(monkeypatch):
    """A stray untracked keystone/ folder in the repo root would shadow the package."""
    root = str(LG.parents[1])
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p not in (root, "")])
    for m in [m for m in sys.modules if m == "keystone" or m.startswith("keystone.")]:
        monkeypatch.delitem(sys.modules, m)


def test_apidiff_finds_what_the_legacy_app_uses():
    wheels = LG / ".wheels"
    if not (list(wheels.glob("langgraph==0.2.76/*.whl")) and list(wheels.glob("langgraph==1.0.0/*.whl"))):
        pytest.skip("wheels not cached (needs network)")
    sys.path.insert(0, str(LG))
    import apidiff
    import run as lg

    with tempfile.TemporaryDirectory() as tmp:
        old, new = Path(tmp) / "old", Path(tmp) / "new"
        lg.unpack(["langgraph==0.2.76"], old)
        lg.unpack(["langgraph==1.0.0", "langgraph-prebuilt==1.0.0"], new)
        hits = apidiff.affected(apidiff.diff(old, new), LG.parent / "legacy_app" / "app")
    found = {(c.name.split(".")[-1], h.split(":")[0]) for c in hits for h in c.hits}
    assert {("ToolExecutor", "tools.py"), ("MessageGraph", "graph.py"), ("NodeInterrupt", "review.py"),
            ("create_react_agent", "agent.py"), ("ValidationNode", "review.py")} <= found
    assert not any(f == "report.py" for _, f in found)


def test_scripted_migration_ends_at_act(capsys):
    """The tool loop, the gate and the real pytest checks run; only the model is replaced by a script."""
    if not list((LG / ".wheels").glob("langgraph==0.2.76/*.whl")):
        pytest.skip("wheels not cached (needs network)")
    sys.path.insert(0, str(LG))
    import migrate

    keys = ["agent.py", "tools.py", "review.py", "graph.py"]
    fixes = [("write_file", {"path": f"app/{k}", "content": (LG.parent / "legacy_solution" / "app" / k).read_text()})
             for k in keys]
    script = iter([("gate", {})] + [("run_check", {"check": k}) for k in keys] + fixes
                  + [("run_check", {"check": k}) for k in keys])

    class Client:
        messages = property(lambda self: self)

        def create(self, **_):
            step = next(script, None)
            if step is None:
                return N(content=[N(type="text", text="done")])
            return N(content=[N(type="tool_use", id="t", name=step[0], input=step[1])])

    with tempfile.TemporaryDirectory() as tmp:
        migrate.main(f"{tmp}/m.rl", Path(tmp), llm=True, client=Client())
    out = capsys.readouterr().out
    assert out.count("FAIL") == 4 and out.count("PASS") == 4  # all four broken files, all four fixed
    assert "final gate -> ACT" in out


def test_env_file_is_loaded(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(LG.parent))
    import llm_agent

    f = tmp_path / ".env"
    f.write_text('# c\nAWS_REGION="eu-west-1"\nexport KEYSTONE_X=1\nEMPTY=\n')
    monkeypatch.delenv("EMPTY", raising=False)
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    llm_agent.load_env(f)
    assert os.environ["AWS_REGION"] == "eu-west-1" and os.environ["KEYSTONE_X"] == "1"
    assert "EMPTY" not in os.environ
    monkeypatch.delenv("KEYSTONE_X")
