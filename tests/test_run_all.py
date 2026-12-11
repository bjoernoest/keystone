import runpy
from pathlib import Path


def test_combined_demo_routes_verify_then_replan(tmp_path, capsys):
    mod = runpy.run_path(str(Path(__file__).parent.parent / "demo" / "run_all.py"))
    mod["main"](str(tmp_path / "v.rl"), str(tmp_path))
    out = capsys.readouterr().out
    assert "Without Keystone: gate -> ACT" in out
    assert "With Keystone:    gate -> VERIFY" in out
    assert "gate -> REPLAN" in out
