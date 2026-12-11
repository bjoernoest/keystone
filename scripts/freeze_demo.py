"""Regenerate the committed demo artefacts after a change to the engine or the scenario.

Writes:
  demo/world/              the project after the run (brief + vendor docs incl. the changed license)
  demo/plumbline-demo.rl      the store after the full run (sources resolve to demo/world)
  demo/plumbline-demo.fingerprint
  demo/expected_output.txt output of `plumbline demo --replay`, without the machine-specific store line
  demo/plumbline-demo.html    the graph view of the store (open it in a browser, no install needed)

tests/e2e/test_frozen.py fails if any of these is out of date.
"""
import subprocess
import sys

from plumbline import Plumbline
from plumbline.demo import DEMO_DIR, run_scenario
from plumbline.viewer import render


def judge_output() -> str:
    p = subprocess.run([sys.executable, "-m", "plumbline.cli", "demo", "--replay"], capture_output=True, text=True,
                       check=True)
    return "\n".join(line for line in p.stdout.splitlines() if "store:" not in line) + "\n"


def main() -> int:
    store = DEMO_DIR / "plumbline-demo.rl"
    if store.exists():
        store.unlink()
    result = run_scenario(DEMO_DIR / "scenario.yaml", workdir=DEMO_DIR / "world", store_path=store,
                          say=lambda _: None)
    (DEMO_DIR / "plumbline-demo.fingerprint").write_text(result["fingerprint"] + "\n")
    (DEMO_DIR / "expected_output.txt").write_text(judge_output())
    rx = Plumbline(str(store), read_only=True)
    (DEMO_DIR / "plumbline-demo.html").write_text(render(rx.store.export(), source="demo/plumbline-demo.rl"))
    rx.close()
    print(f"froze {store} ({store.stat().st_size} bytes), fingerprint {result['fingerprint'][:12]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
