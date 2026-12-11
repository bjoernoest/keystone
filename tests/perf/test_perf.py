"""NFR-7: check plus propagation on a 10,000-node graph in under 5 s."""
import subprocess
import sys
from pathlib import Path

PERF = Path(__file__).resolve().parents[2] / "bench" / "perf.py"


def test_ten_thousand_nodes_under_five_seconds():
    p = subprocess.run([sys.executable, str(PERF), "--nodes", "10000"], capture_output=True, text=True,
                       timeout=600)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "NFR-7 met" in p.stdout
