"""JavaScript and TypeScript for the function index, read by the TypeScript compiler through Node.

Node and TypeScript 5 or 6 are used if they are there, first the project's own copy, then a global one.
TypeScript 7 has no compiler API that JavaScript can call; ``@typescript/typescript6`` can be installed next to it.
``KEYSTONE_TYPESCRIPT`` can point to another copy.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

EXTENSIONS = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts")
MAX_BYTES = 1_000_000  # larger files are bundles
SCRIPT = Path(__file__).parent / "static" / "scan_js.cjs"


class Unavailable(RuntimeError):
    """Node or the TypeScript compiler is missing, or failed."""


def is_js(name: str) -> bool:
    return name.endswith(EXTENSIONS) and not name.endswith((".d.ts", ".d.mts", ".d.cts")) and ".min." not in name


def _run(root: Path, mode: str, files: list[dict], timeout: int) -> dict:
    node = os.environ.get("KEYSTONE_NODE") or shutil.which("node")
    if not node:
        raise Unavailable("Node.js was not found")
    try:
        r = subprocess.run([node, "--max-old-space-size=4096", str(SCRIPT)], input=json.dumps({"root": str(root), "mode": mode, "files": files}),
                           capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise Unavailable(f"reading them took more than {timeout} seconds") from e
    except OSError as e:
        raise Unavailable(str(e)) from e
    if r.returncode:
        raise Unavailable((r.stderr.strip().splitlines() or ["Node failed"])[-1][:300])
    data = json.loads(r.stdout)
    if "error" in data:
        raise Unavailable(data["error"])
    return data


def functions(root: Path, files: list[dict]) -> dict[str, list[dict] | None]:
    """Functions per file; None for a file that does not parse. ``files``: ``{"path": ..., "text": optional}``."""
    return _run(root, "parse", files, 120)["files"] if files else {}


def uses(root: Path, paths: list[str]) -> list[dict]:
    return _run(root, "uses", [{"path": p} for p in paths], 300)["uses"]
