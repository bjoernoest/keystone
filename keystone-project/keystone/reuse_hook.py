"""Claude Code PostToolUse hook: tell the agent when a function it just added looks like an existing one.

It runs after the edit and never blocks: similar code is sometimes intended, and the agent can judge that
once it knows. Only functions that were not in the file before are looked at, so each is reported once.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from . import js_scan
from .code_index import CodeIndex, Function, Match, functions_in

LIMIT = 5
WHY = {"identical": "has the same body as", "similar": "is very similar to", "name": "has nearly the same name and as many parameters as"}


def _before(index: CodeIndex, rel: str) -> set[str] | None:
    """The functions the file had before this edit; None if there is no way to tell."""
    if index.previous:
        return {f["qual"] for f in index.previous.get(rel, {"functions": []})["functions"]}
    try:  # first run: compare with the last commit
        def git(*args: str) -> subprocess.CompletedProcess:
            return subprocess.run(["git", "-C", str(index.root), *args], capture_output=True, text=True, timeout=10)
        if git("rev-parse", "--verify", "HEAD").returncode:
            return None
        old = git("show", f"HEAD:./{rel}")
        return {f["qual"] for f in functions_in(index.root, rel, old.stdout)} if old.returncode == 0 else set()
    except (OSError, SyntaxError, ValueError, subprocess.TimeoutExpired, js_scan.Unavailable):
        return None


def new_lookalikes(index: CodeIndex, rel: str) -> list[tuple[Function, Match]]:
    before = _before(index, rel)
    if before is None:
        return []
    out = []
    for f in index.functions.values():
        if f.path == rel and f.qual not in before and not f.nested and not f.test and not f.name.startswith("__"):
            # Two functions added together are the agent's own design; compare with what was there.
            old = [m for m in index.similar(f.id) if m.function.path != rel or m.function.qual in before]
            if old:
                out.append((f, old[0]))
    return out


def message(index: CodeIndex, found: list[tuple[Function, Match]]) -> str:
    lines = ["Keystone: possible double development."]
    for f, m in found[:LIMIT]:
        used = ""
        if f.language == "python":  # elsewhere it needs the type checker, too slow for every edit
            users = len({u.caller for u in index.callers(m.function.id) if u.certain})
            used = f", used in {users} place{'' if users == 1 else 's'}"
        doc = f' "{m.function.doc[:120]}"' if m.function.doc else ""
        lines.append(f"- {f.id} ({f.place}) {WHY[m.why]} {m.function.id}{m.function.signature} "
                     f"({m.function.place}{used}).{doc}")
    if len(found) > LIMIT:
        lines.append(f"- and {len(found) - LIMIT} more; run `keystone duplicates`")
    lines.append("Compare them. Prefer using or extending the existing function. If you are moving it, remove the old one. "
                 "If both are needed, keep them and say why.")
    return "\n".join(lines)


def main() -> int:
    call = json.load(sys.stdin)
    given = (call.get("tool_input") or {}).get("file_path") or ""
    if not given.endswith(".py") and not js_scan.is_js(given):
        return 0
    cwd = Path(call.get("cwd") or os.getcwd())
    file = (cwd / given).resolve()
    roots = [Path(os.environ.get("CLAUDE_PROJECT_DIR") or cwd).resolve(), cwd.resolve()]
    if (cwd / ".git").is_file():
        roots.reverse()  # a git worktree is a project of its own, even inside the main one
    root = next((r for r in roots if file.is_relative_to(r)), None)
    if root is None or not file.exists():
        return 0
    index = CodeIndex(root)
    found = new_lookalikes(index, file.relative_to(root).as_posix())
    if found:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": message(index, found)}}))
    return 0
