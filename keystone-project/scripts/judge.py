"""One command for judges: tests, demo, validation, viewer."""
import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    steps = [
        [sys.executable, "-m", "pytest", "-q"],
        [sys.executable, "-m", "keystone.cli", "demo"],
        [sys.executable, "-m", "keystone.cli", "validate", "--synthetic"],
    ]
    with tempfile.TemporaryDirectory() as tmp:
        steps.append([sys.executable, "-m", "keystone.cli", "view", "-o", str(Path(tmp) / "v.html")])
        for cmd in steps:
            print("+", " ".join(cmd), flush=True)
            if subprocess.run(cmd, cwd=root).returncode:
                return 1
        if not (Path(tmp) / "v.html").stat().st_size:
            print("viewer was empty", file=sys.stderr)
            return 1
    print("All Keystone checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
