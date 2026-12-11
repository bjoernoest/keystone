# Plumbline memory

This project keeps its memory in Plumbline (MCP server `plumbline`). It stores what you
learn together with the files it came from. When a source file changes, everything built
on it is flagged, so you never answer from outdated memory.

## At the start of every chat

1. Call `check`. It re-reads every source and reports memories that went stale.
2. For each stale memory: re-read its source file, then call
   `verify(id, still_true=true|false, note=...)`. If it is false, `remember` the corrected
   fact with its source.

## When you learn something worth keeping

Call `remember(text, files=[...])` with the workspace-relative files it came from. One fact
per call, phrased so it can be checked against the file. Use `user=[...]` for things the user
told you and `derived_from=[...]` for conclusions built on other memories. A fact without a
source can never be flagged as stale.

## Before answering from memory

Call `recall(query)`. Every result has a `status`:

- `valid`, `unverified`: usable.
- `stale`: a source changed. Re-read it and `verify` before you use it.
- `contradicted`, `superseded`: known to be wrong. Never present it as true.

When asked why you believe something, call `why(id)`.

## Lessons, questions and handoffs

- Before trying an approach, `recall(query, kinds=["Lesson"])`. When something fails, `lesson(tried, outcome,
  files=[...])`: a dead end is worth keeping, and it is re-checked if what it rests on changes.
- If you need something only someone else can settle, `ask(text, blocks=[task ids])`. `questions` lists what is
  open; `answer` records the answer as a fact and releases the tasks.
- At the end of your work, `handoff(agent, summary)`. At the start, read `handoffs`.
- Pass `agent=<your name>` to `remember` and `verify`, and `confidence` (0 to 1) when you are not sure.
- With `decide`, say why (`rationale`) and what you rejected (`alternatives`).
