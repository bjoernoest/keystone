---
name: plumbline
description: Use the Plumbline MCP tools to keep project memory that knows when it is stale. Use at the start of every session, before answering from remembered facts, and whenever you learn something about this project worth keeping.
---

# Plumbline memory

Plumbline stores what you learn together with where you learned it. When a source
file changes, everything built on it is flagged, so you never answer from
outdated memory.

## At the start of a session

1. Call `check`. It re-reads every source and reports memories that went stale.
2. For each stale memory: re-read its source, then call
   `verify(id, still_true=true|false, note=...)`. If it is false, `remember` the
   corrected fact with its source.

## When you learn something worth keeping

Call `remember(text, files=[...])` with the files it came from. Prefer one fact
per call, phrased so it can be checked against the file. Use `user=[...]` for
things the user told you and `derived_from=[...]` for conclusions built on other
memories. A fact without a source can never be flagged as stale. If a page only
repeats something published elsewhere, pass `origin` (its DOI, URL or name), so that copies
are not counted as independent evidence.

With one file or page, pass `quote` (the exact words, enough to carry the meaning) or, for
Python, `symbol` (`refresh`, `Session.ttl`). Then only an edit to that part makes the fact
stale. After you `verify` a fact whose quote is gone, `remember` the same text with the new
quote.

## Before answering from memory

Call `recall(query)`. Every result has a `status`:

- `valid`, `unverified`: usable; say where it comes from if it matters.
- `stale`: a source changed. Re-read it and `verify` before you use it.
- `contradicted`, `superseded`: known to be wrong. Never present it as true.

When asked why you believe something, call `why(id)`: it shows the sources and
how the memory changed over time.

## Files that depend on a belief

When code rests on something that could turn out wrong, say so: pass `affects=["src/auth/"]` to `assume`,
`decide` or `add_task`, or call `affects(id, files)`. Paths are relative to the project root.

If an edit is refused with "Plumbline blocked this edit", the message names the belief and its sources.
Read them, call `verify` (or `decide(..., supersedes=...)` for an invalid decision), then retry. Never verify
something you did not check, and do not write the file another way, such as through the shell.

## Before writing a new function

In a Python, JavaScript or TypeScript project with the `keystone` command, look first: `keystone find "round an invoice total"`. Use or extend what
is there. Before changing or removing a function, run `keystone callers <name>` and look at the possible uses too: they are
method calls whose class could not be worked out. If a message says that a function you just wrote looks like another one,
compare the two. Keep both only for a reason, and tell the user what it is.

## Lessons, questions and handoffs

- Before trying an approach, `recall(query, kinds=["Lesson"])`. When something fails, `lesson(tried, outcome,
  files=[...])`: a dead end is worth keeping, and it is re-checked if what it rests on changes.
- If you need something only someone else can settle, `ask(text, blocks=[task ids])`. `questions` lists what is
  open; `answer` records the answer as a fact and releases the tasks.
- At the end of your work, `handoff(agent, summary)`. At the start, read `handoffs`.
- Pass `agent=<your name>` to `remember` and `verify`, and `confidence` (0 to 1) when you are not sure.
- With `decide`, say why (`rationale`) and what you rejected (`alternatives`).

## In a team (shared server)

- Pass `agent=<your name>` on every call. Your claims stay alive while you work, and
  notices for you arrive in the results. A `reopened` notice means: stop that task now;
  anything you complete for it is discarded.
- Ask `next_step` what to do and do exactly that item. Its `context` tells you why the item
  is up, which files to read, what it rests on, notes from other agents and, for a redo,
  the previous output. Then `complete` the task or `verify` the belief. Repeat until `idle`.
- Use `note(about, text)` to tell the others what they need to know (what a changed source now
  says, partial progress). `release(id, note=...)` hands an item back with a note.
