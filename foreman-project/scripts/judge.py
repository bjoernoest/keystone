"""One command for judges: tests, demo, and a graph export."""
import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    steps = [
        [sys.executable, "-m", "pytest", "-q"],
        [sys.executable, "-m", "foreman.cli", "demo"],
    ]
    for cmd in steps:
        print("+", " ".join(cmd), flush=True)
        if subprocess.run(cmd, cwd=root).returncode:
            return 1
    print("All Foreman checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
