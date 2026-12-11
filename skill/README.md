# Plumbline for a single coding agent

Copy these into your project to give Claude Code (or any MCP client) memory that
knows when it is stale:

```bash
mkdir -p .plumbline .claude/skills/plumbline
cp skill/SKILL.md .claude/skills/plumbline/SKILL.md
cp skill/hooks/session-start.sh .plumbline/session-start.sh
claude mcp add plumbline -- plumbline --store .plumbline/memory.rl serve-mcp
```

Then add the `SessionStart` hook from `claude-settings.example.json` to
`.claude/settings.json`. At the start of each session the hook runs
`plumbline check` and puts the list of stale memories into the agent's context.
If the MCP server is already holding the store, the hook tells the agent to call
the `check` tool instead (only one process may open a `.rl` file).

Commit `.plumbline/memory.rl` if the whole team should share the memory.

Using VS Code instead? See [docs/VSCODE.md](../docs/VSCODE.md) and the ready-made files in [`skill/vscode/`](vscode).
