# Plumbline in VS Code

Plumbline is an MCP server, so it works with any VS Code agent that supports MCP: GitHub
Copilot in agent mode, and other MCP-capable extensions. There is no Plumbline extension.

> Status: the config follows VS Code's documented `mcp.json` format, but it has not been tested
> against a live VS Code in this repository. If something differs in your VS Code version, the
> server command itself is always `plumbline --store <file> serve-mcp`.

## 1. Solo: one project, one agent

**Install** Plumbline somewhere VS Code can run it:

```bash
pip install /path/to/plumbline        # or into the project's .venv
mkdir -p .vscode .github .plumbline
```

**Add the server.** Copy [`skill/vscode/mcp.json`](../skill/vscode/mcp.json) to `.vscode/mcp.json`:

```json
{
  "servers": {
    "plumbline": {
      "type": "stdio",
      "command": "plumbline",
      "args": ["--store", "${workspaceFolder}/.plumbline/memory.rl", "serve-mcp"]
    }
  }
}
```

Note that the top-level key is `servers`, not `mcpServers` (that is Claude Code's format).
If `plumbline` is installed in a virtual environment, use its full path as `command`, for
example `"${workspaceFolder}/.venv/bin/plumbline"` (`.venv\\Scripts\\plumbline.exe` on Windows).

**Start it.** Open `.vscode/mcp.json`; VS Code shows a **Start** lens above the server. You can also
run **MCP: List Servers** from the Command Palette. Then open Copilot Chat, switch to **Agent**
mode, and open the tools picker: the Plumbline tools (`remember`, `recall`, `check`, `verify`, …)
should be listed and ticked.

**Tell the agent how to use it.** Copy
[`skill/vscode/copilot-instructions.md`](../skill/vscode/copilot-instructions.md) to
`.github/copilot-instructions.md` (or append it to the file if you already have one). Copilot
includes that file in every chat, and it plays the role the skill and `SessionStart` hook play in
Claude Code: call `check` first, `remember` with sources, `recall` before answering from memory.

**Try it.**

1. Ask: *"Read `src/auth.py` and remember how authentication works."* The agent should call
   `remember` with `files=["src/auth.py"]`.
2. Edit `src/auth.py` (or `git pull` a teammate's change to it).
3. In a new chat, ask: *"How does authentication work here?"* The instructions make the agent call
   `check` first; it reports the memory as stale, re-reads the file, and calls `verify`.

Commit `.plumbline/memory.rl` and `.vscode/mcp.json` if the team should share the memory.

### What differs from Claude Code

| | Claude Code | VS Code |
| --- | --- | --- |
| Config file | `claude mcp add …` or `.mcp.json` | `.vscode/mcp.json`, key `servers` |
| Instructions | skill (`SKILL.md`) | `.github/copilot-instructions.md` |
| Stale check at session start | `SessionStart` hook runs automatically | none: the instructions ask the agent to call `check` (see below for a stricter option) |

### Optional: check on folder open

VS Code has no session hook, but a task can run the check when the folder opens. Add to
`.vscode/tasks.json`:

```json
{
  "version": "2.0.0",
  "tasks": [
    {
      "label": "Plumbline check",
      "type": "shell",
      "command": "plumbline --store .plumbline/memory.rl check",
      "runOptions": { "runOn": "folderOpen" },
      "problemMatcher": []
    }
  ]
}
```

This shows you what is stale in the terminal panel. It does not feed the agent. It also fails with
exit code 5 once the MCP server is running, because only one process may open the store; use it
when the server is not started yet, or rely on the agent's `check` call instead.

## 2. A team of agents: one shared server

Run the server once, outside VS Code (see [manual §5](MANUAL.md)):

```bash
plumbline --store team.rl serve-mcp --transport http --port 8765
```

Then point VS Code at it with [`skill/vscode/mcp-team.json`](../skill/vscode/mcp-team.json) as
`.vscode/mcp.json`:

```json
{
  "servers": {
    "plumbline": { "type": "http", "url": "http://127.0.0.1:8765/mcp" }
  }
}
```

The server listens on `127.0.0.1` only. Every agent that connects shares one memory, and the live
graph is at `http://127.0.0.1:8765/viewer`. Do not also start the stdio config for the same store:
only one process may open a `.rl` file.

## 3. GitHub code

Plumbline watches **files in your working tree**, not GitHub itself. A change on GitHub reaches
the memory once it is on disk (`git pull`, or switching branches). After that, `check` sees the new
file hash and flags every memory built on that file. Sources can also be URLs (`urls=[...]`), which
are re-fetched and hashed the same way.

## Troubleshooting

- **Tools do not show up.** Run **MCP: List Servers**, select `plumbline`, and **Show Output**. A
  `command not found` means VS Code cannot see `plumbline`; use the full path (see above).
- **"… is held by another process" (exit code 5).** Something else has the store open, usually
  a second MCP server or a CLI command run while the server is up. Stop it, or use the agent's
  tools instead of the CLI.
- **Agent never calls `check`.** Confirm `.github/copilot-instructions.md` is present and that
  Copilot is in Agent mode. You can also start a chat with *"call plumbline check first"*.
