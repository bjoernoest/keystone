"""Solo demo: a coding agent's memory goes stale when a teammate edits a file.

Two agents keep the same notes about a sample repo. A plain memory agent stores
strings; the Plumbline agent stores facts linked to the file they came from. A
teammate replaces JWT with session cookies. In the next session the start-up
hook (``skill/hooks/session-start.sh``) runs ``plumbline check``; the Plumbline agent
sees the stale memory, re-reads the file and corrects itself before answering.
The plain agent answers "JWT" with confidence.

Scripted (no model): the point is what the memory layer tells the agent.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

from .paths import repo_dir
from .core import Plumbline
from .demo import SimClock

REPO = repo_dir("examples") / "solo-repo"
HOOK = repo_dir("skill") / "hooks" / "session-start.sh"
QUESTION = "How does the Atlas API authenticate users?"


def run_hook(workdir: Path, store: Path) -> str:
    env = {**os.environ, "PLUMBLINE_STORE": str(store), "PLUMBLINE_BIN": f"{sys.executable} -m plumbline.cli"}
    p = subprocess.run(["bash", str(HOOK)], cwd=workdir, env=env, capture_output=True, text=True, timeout=120)
    return p.stdout.strip()


def run_solo(workdir: Path | str | None = None, say: Callable[[str], None] = print) -> dict:
    workdir = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="plumbline-solo-"))
    if workdir.exists():
        shutil.rmtree(workdir)
    shutil.copytree(REPO, workdir, ignore=shutil.ignore_patterns("changes"))
    store = workdir / ".plumbline" / "memory.rl"
    store.parent.mkdir(parents=True, exist_ok=True)
    clock = SimClock()

    # ---- session 1 -----------------------------------------------------------
    say("Session 1: the agent reads src/auth.py and takes notes.")
    plain_memory = [
        "Auth uses JWT bearer tokens (HS256), configured in src/auth.py",
        "Access tokens expire after 15 minutes",
        "The team prefers pytest",
    ]
    rx = Plumbline(str(store), root=workdir, clock=clock)
    f_auth = rx.remember(plain_memory[0], [rx.file("src/auth.py")])
    f_ttl = rx.remember(plain_memory[1], [rx.file("src/auth.py")])
    f_pref = rx.remember(plain_memory[2], [rx.user("we use pytest here")])
    rx.close()
    say(f"  remembered {f_auth}, {f_ttl} (from src/auth.py) and {f_pref} (from the user)")

    # ---- between sessions ----------------------------------------------------
    say("\nA teammate replaces JWT with server-side session cookies in src/auth.py.")
    shutil.copy(REPO / "changes" / "auth.py", workdir / "src" / "auth.py")

    # ---- session 2 -----------------------------------------------------------
    say("\nSession 2 starts. The session-start hook runs `plumbline check`:")
    hook_out = run_hook(workdir, store)
    say("  " + hook_out.replace("\n", "\n  "))

    say(f"\nUser: {QUESTION}")
    plain_answer = next(m for m in plain_memory if "Auth" in m)
    say(f"  plain memory agent: \"{plain_answer}.\"   <- confidently wrong")

    rx = Plumbline(str(store), root=workdir, clock=clock)
    hits = rx.recall("auth JWT tokens")
    flagged = [h for h in hits if h.get("warning")]
    say(f"  plumbline agent: recall returns {len(hits)} memories, {len(flagged)} flagged: "
        + "; ".join(f"{h['id']} {h['warning'].split(':')[0]}" for h in flagged))
    say("  plumbline agent re-reads src/auth.py and corrects its memory:")
    for h in flagged:
        rx.verify(h["id"], False, note="src/auth.py now uses session cookies")
    f_new = rx.remember("Auth uses server-side sessions: an opaque id in the HttpOnly cookie atlas_session, "
                        "configured in src/auth.py", [rx.file("src/auth.py")])
    f_new_ttl = rx.remember("Sessions last 8 hours", [rx.file("src/auth.py")])
    answer = rx.get(f_new)["text"]
    say(f"  plumbline agent: \"{answer}.\"")
    why = rx.why(f_auth)
    last = why["history"][0]
    say(f"\nwhy({f_auth}): {last['from']} -> {last['to']} ({last['event']}); "
        f"earlier: {why['history'][1]['from']} -> {why['history'][1]['to']} because src/auth.py changed")
    result = {
        "hook_output": hook_out,
        "flagged": [h["id"] for h in flagged],
        "contradicted": [f_auth, f_ttl],
        "untouched": rx.get(f_pref)["status"],
        "new_facts": [f_new, f_new_ttl],
        "plain_answer": plain_answer,
        "plumbline_answer": answer,
        "store": str(store),
    }
    rx.close()
    return result
