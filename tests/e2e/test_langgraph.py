"""The LangGraph example: the same team, three memories; only Plumbline is right without waste."""
import importlib.util
import sys
from pathlib import Path

import pytest

pytest.importorskip("langgraph")
spec = importlib.util.spec_from_file_location(
    "plumbline_team", Path(__file__).resolve().parents[2] / "examples" / "langgraph" / "plumbline_team.py")
team = importlib.util.module_from_spec(spec)
sys.modules["plumbline_team"] = team   # LangGraph resolves the state's type hints through sys.modules
spec.loader.exec_module(team)

from plumbline.demo import DEMO_DIR, load_scenario  # noqa: E402


def results(scenario_path, tmp_path):
    sc = load_scenario(scenario_path)
    return {r["memory"]: r for r in (team.run(cls, sc, tmp_path / cls.__name__)
                                     for cls in (team.PlainMemory, team.RedoAllMemory, team.PlumblineMemory))}


def test_license_change(tmp_path):
    r = results(DEMO_DIR / "scenario.yaml", tmp_path)
    plain, redo, sw = r["plain LangGraph store"], r["store + redo everything"], r["Plumbline"]
    assert plain["answer"].startswith("Recommend DBX") and len(plain["missed"]) == 2
    assert redo["answer"].startswith("Recommend Graphly") and len(redo["wasted"]) == 6 and redo["rechecks"] == 10
    assert sw["answer"].startswith("Recommend Graphly") and sw["redone"] == ["t_dbx_deploy", "t_dbx_schema"]
    assert sw["missed"] == [] and sw["wasted"] == [] and sw["rechecks"] == 1
    assert sw["calls_after_change"] < redo["calls_after_change"]
    assert "docs/graphly/LICENSE.md" in sw["answer"]


def test_editorial_fix(tmp_path):
    r = results(DEMO_DIR.parent / "bench" / "scenarios" / "editorial-fix.yaml", tmp_path)
    sw, redo = r["Plumbline"], r["store + redo everything"]
    assert sw["redone"] == [] and sw["rechecks"] == 1
    assert len(redo["wasted"]) == 8
