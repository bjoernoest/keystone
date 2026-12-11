"""Committed demo artefacts (NFR-1, NFR-3, NFR-4): up to date, portable, reproducible.

If one of these fails after an intended change, run `python scripts/freeze_demo.py`.
"""
import shutil
import subprocess
import sys

from plumbline import Plumbline
from plumbline.demo import DEMO_DIR, run_scenario

STORE = DEMO_DIR / "plumbline-demo.rl"


def test_committed_store_opens_read_only_and_matches_fingerprint():
    before = STORE.read_bytes()
    rx = Plumbline(str(STORE), read_only=True)
    try:
        assert rx.store.fingerprint() == (DEMO_DIR / "plumbline-demo.fingerprint").read_text().strip()
        assert rx.root == (DEMO_DIR / "world").resolve()          # sources resolve on any clone
        assert rx.status()["counts"]["Task"] == {"done": 8}
    finally:
        rx.close()
    assert STORE.read_bytes() == before                              # inspection never writes


def test_committed_store_is_up_to_date_with_the_code(tmp_path):
    result = run_scenario(DEMO_DIR / "scenario.yaml", workdir=tmp_path / "w", say=lambda _: None)
    assert result["fingerprint"] == (DEMO_DIR / "plumbline-demo.fingerprint").read_text().strip()


def test_judge_run_output_matches_expected():
    p = subprocess.run([sys.executable, "-m", "plumbline.cli", "demo", "--replay"], capture_output=True,
                       text=True, timeout=300)
    assert p.returncode == 0, p.stderr
    out = "\n".join(line for line in p.stdout.splitlines() if "store:" not in line) + "\n"
    assert out == (DEMO_DIR / "expected_output.txt").read_text()


def test_store_finds_its_sources_after_moving(tmp_path):
    proj = tmp_path / "a" / "proj"
    (proj / ".plumbline").mkdir(parents=True)
    (proj / "src.md").write_text("x")
    rx = Plumbline(str(proj / ".plumbline" / "m.rl"), root=proj)
    rx.remember("x", [rx.file("src.md")])
    rx.close()
    moved = tmp_path / "b" / "proj"
    shutil.move(str(proj), str(moved))
    rx = Plumbline(str(moved / ".plumbline" / "m.rl"))                    # no root given
    try:
        assert rx.root == moved.resolve()
        assert rx.check()["changed_sources"] == []
    finally:
        rx.close()


def test_committed_graph_view_matches_the_store():
    from plumbline.viewer import render

    rx = Plumbline(str(STORE), read_only=True)
    try:
        expected = render(rx.store.export(), source="demo/plumbline-demo.rl")
    finally:
        rx.close()
    assert (DEMO_DIR / "plumbline-demo.html").read_text() == expected
