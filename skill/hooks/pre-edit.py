#!/usr/bin/env python3
"""Claude Code PreToolUse hook for Plumbline: refuse edits to files that depend on a weak belief.

Reads the guard file that Plumbline keeps next to its store, so it needs no packages and works while
the MCP server holds the store. It prints a decision only to deny; otherwise it stays silent and the
normal permission rules apply. Files that nobody tied to a belief are never blocked.

  PLUMBLINE_STORE  store file (default: .plumbline/memory.rl in the project)

It covers the editing tools. A shell command that writes files is not checked.
"""
import json
import os
import re
import sys

FOLD = sys.platform in ("darwin", "win32")  # file names ignore case


def pattern(p):
    """``*`` and ``?`` stay within a folder, ``**`` crosses folders, a trailing slash means everything below."""
    if p.endswith("/"):
        p += "**"
    out, i = "", 0
    while i < len(p):
        if p.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif p.startswith("**", i):
            out, i = out + ".*", i + 2
        else:
            out += {"*": "[^/]*", "?": "[^/]"}.get(p[i], re.escape(p[i]))
            i += 1
    return re.compile(out, re.I if FOLD else 0)


def names(path, roots):
    """The file's project-relative names, as written and with symlinks resolved."""
    out = set()
    for root in roots:
        for a, b in ((os.path.abspath(path), os.path.abspath(root)), (os.path.realpath(path), os.path.realpath(root))):
            try:
                rel = os.path.relpath(a, b).replace(os.sep, "/")
            except ValueError:  # another drive
                continue
            if rel != ".." and not rel.startswith("../"):
                out.add(rel)
    return out


def short(text):
    text = " ".join(str(text).split())
    return text if len(text) <= 160 else text[:157] + "..."


def reason(file, hits):
    lines, steps = [f"Plumbline blocked this edit: {file} depends on something that needs a check first."], []
    for hit in hits:
        for c in hit["causes"]:
            via = "" if c["id"] == hit["node"] else f" ({hit['node']} \"{short(hit['text'])}\" rests on it)"
            lines.append(f"- {c['kind']} {c['id']} \"{short(c['text'])}\" {c['why']}.{via}")
            read = f"re-read {', '.join(c['sources'][:8])}, then " if c["sources"] else ""
            step = (f"decide(..., rests_on=[...], supersedes=\"{c['id']}\")" if c["do"] == "replan"
                    else f"{read}verify(id=\"{c['id']}\", still_true=true or false)")
            if step not in steps:
                steps.append(step)
    return "\n".join(lines + ["Do this with the Plumbline tools, then retry the edit:"] + [f"- {s}" for s in steps]
                     + ["Verify only what you have checked. Other files are not affected."])


def deny(text):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": text[:9000]}}))


def main():
    call = json.load(sys.stdin)
    given = call.get("tool_input") or {}
    file = given.get("file_path") or given.get("notebook_path")
    if not file:
        return
    cwd = call.get("cwd") or os.getcwd()
    project = os.environ.get("CLAUDE_PROJECT_DIR") or cwd
    store = os.path.join(project, os.environ.get("PLUMBLINE_STORE") or ".plumbline/memory.rl")
    guard = store + ".guard.json"
    file = os.path.join(cwd, file)
    if os.path.realpath(file) == os.path.realpath(guard):
        return deny("Plumbline writes this file itself. Use its tools to verify or replace the belief.")
    if not os.path.exists(guard):
        return
    try:
        with open(guard, encoding="utf-8") as f:
            data = json.load(f)
        roots = [os.path.join(os.path.dirname(os.path.realpath(guard)), data["root"]), project]
        if os.path.exists(os.path.join(cwd, ".git")):
            roots.append(cwd)  # a git worktree has the same layout as the project
        rel = names(file, roots)
        hits = [b for b in data["blocks"] if any(pattern(p).fullmatch(n) for p in b["files"] for n in rel)]
        text = reason(min(rel, key=len), hits) if hits else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        # A broken guard file must not lock the project, but it should not go unnoticed either.
        print(json.dumps({"systemMessage": f"Plumbline: edits are not being checked, {guard} is unreadable ({e})."}))
        return
    if text:
        deny(text)


if __name__ == "__main__":
    main()
