# Plumbline for a single coding agent

Copy these into your project to give Claude Code (or any MCP client) memory that
knows when it is stale:

```bash
mkdir -p .plumbline .claude/skills/plumbline
cp skill/SKILL.md .claude/skills/plumbline/SKILL.md
cp skill/hooks/session-start.sh skill/hooks/pre-edit.py .plumbline/
claude mcp add plumbline -- plumbline --store .plumbline/memory.rl serve-mcp
```

Then add the `SessionStart` hook from `claude-settings.example.json` to
`.claude/settings.json`. At the start of each session the hook runs
`plumbline check` and puts the list of stale memories into the agent's context.
If the MCP server is already holding the store, the hook tells the agent to call
the `check` tool instead (only one process may open a `.rl` file).

Add the `PreToolUse` hook from the same file to block edits to files that depend on a weak belief. It blocks
nothing until files are tied to a belief with `affects`; [the manual](../docs/MANUAL.md#43-block-edits-that-rest-on-a-weak-belief)
has the rules. Install the `keystone` package in the same environment to also catch assumptions whose
sources all come from one origin.

The `PostToolUse` hook in that file tells the agent when a Python, JavaScript or TypeScript function it just added looks like one that already
exists. It only warns. It needs the `keystone` package and does nothing without it. JavaScript and TypeScript also need
Node and TypeScript 5 or 6 (`npm install --save-dev @typescript/typescript6`, also next to TypeScript 7).

Commit `.plumbline/memory.rl` if the whole team should share the memory.

Using VS Code instead? See [docs/VSCODE.md](../docs/VSCODE.md) and the ready-made files in [`skill/vscode/`](vscode).
