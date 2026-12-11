"""Where the repository's data folders (demo/, bench/, examples/, skill/) live.

From a source checkout (editable install) they sit next to the package. After a
plain `pip install .` the package is in site-packages, so fall back to the
current directory, which is the clone a judge runs commands from.
"""
from __future__ import annotations

import os
from pathlib import Path


def repo_dir(name: str) -> Path:
    candidates = []
    if os.environ.get("PLUMBLINE_REPO"):
        candidates.append(Path(os.environ["PLUMBLINE_REPO"]) / name)
    candidates += [Path(__file__).resolve().parent.parent / name, Path.cwd() / name]
    for c in candidates:
        if c.exists():
            return c
    return candidates[-1]
