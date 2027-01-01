"""The demo agent's sandbox (no wheels or network needed)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "demo"))


def test_workspace_behind_a_symlink_is_writable_but_closed(tmp_path):
    from llm_agent import Workspace

    src, real = tmp_path / "src", tmp_path / "real"
    for d in (src / "app", src / "tests", real / "site"):
        d.mkdir(parents=True)
    (tmp_path / "link").symlink_to(real)  # like /var -> /private/var on macOS
    ws = Workspace(tmp_path / "link", tmp_path / "link" / "site", app_src=src)
    ws.resolve("app/agent.py", write=True).write_text("x = 1\n")
    assert (real / "work" / "app" / "agent.py").exists()
    for bad in ("../../src/app/a.py", "site/x.py", "app/notes.txt"):
        with pytest.raises(ValueError):
            ws.resolve(bad, write=True)
