# Plumbline manual

This manual is for people who use Plumbline: to give a coding agent memory that knows when it is
stale, to coordinate a team of agents, or to inspect what a store believes and why. For the short
overview and the hackathon context, see the [README](../README.md). For measurements, see the
[spike notes](../spike) and the benchmark in `bench/`.

Contents

1. [What Plumbline does](#1-what-plumbline-does)
2. [Install](#2-install)
3. [Concepts](#3-concepts)
4. [Memory for one coding agent](#4-memory-for-one-coding-agent)
5. [A team of agents](#5-a-team-of-agents)
6. [Inspecting a store](#6-inspecting-a-store)
7. [Demos, benchmark and recorded runs](#7-demos-benchmark-and-recorded-runs)
8. [Reference](#8-reference)
9. [Troubleshooting](#9-troubleshooting)
10. [Limits](#10-limits)

---

## 1. What Plumbline does

Agents write things down: "auth uses JWT", "DBX is open source", "we recommend DBX". The world
changes underneath them, and they keep answering from the old notes.

Plumbline stores every memory together with **what it came from** (a file, a URL, something the user
said, other memories) and **what was built on it** (assumptions, decisions, tasks). When a source
changes, everything that rests on it is flagged. When something turns out false, exactly the work
that depended on it is reopened, and nothing else.

Everything lives in one file (`.rl`), a [Relate](https://relatedb.ai) graph database.

## 2. Install

Python 3.11 or newer.

```bash
git clone <the repository> plumbline && cd plumbline
python -m venv .venv && . .venv/bin/activate
pip install .                 # or: pip install -e '.[dev]' to run the tests
plumbline --help
```

`pip install '.[bench]'` adds networkx for `plumbline bench`. The demos need nothing else; live LLM
agents need an Anthropic API key (`ANTHROPIC_API_KEY`).

---

## 3. Concepts

### 3.1 The graph

| Node | What it is | Created by |
| --- | --- | --- |
| **Source** | A file, a URL, a user statement, or a task's output. Files and URLs carry a content hash. | `remember` (automatically) |
| **Fact** | Something learned, linked to its sources (`FROM`) or to other facts (`DERIVED_FROM`). Optionally records who wrote it (`by`) and how sure they were (`confidence`); a re-check records `verified_by` and `verified_at`. | `remember` |
| **Lesson** | A fact with `type: lesson`: what was tried and why it failed, so nobody repeats it. It goes stale like any fact. | `lesson` |
| **Assumption** | Something the plan relies on, supported by facts (`SUPPORTED_BY`). | `assume` |
| **Decision** | A choice that rests on assumptions or other decisions (`RESTS_ON`). Can carry a `rationale` and the `alternatives` rejected. | `decide` |
| **Task** | Work that implements a decision (`IMPLEMENTS`) and may depend on other tasks (`DEPENDS_ON`). | `add_task` |
| **Change** | One status change: what, from, to, when, because of what. | every status change |
| **Note** | A message from one agent to whoever works on a node next. | `note`, `release(note=…)` |
| **Question** | Something unresolved. It can block tasks (`BLOCKS`) until answered by a fact (`ANSWERED_BY`) or dropped. Not shown in the graph viewer. | `ask` |
| **Handoff** | A summary one agent leaves for the next: where things stand, what is half done. Not shown in the graph viewer. | `handoff` |
| **Notice** | A message to one agent ("the task you hold was reopened"). | the engine |
| **Agent** | A worker that claims items (`CLAIMED {until, lease}`). | `claim`, `next_step` |

Every dependency edge points **from the dependent to what it rests on**. Ids look like `f-1`,
`a-9`, `d-26`, `t-32`. All kinds share one counter, so ids are unique but not consecutive per kind.

### 3.2 How Plumbline knows something is stale

Plumbline does not judge content. It tracks provenance and notices when a source changes.

1. When a fact is remembered with a file or URL, Plumbline stores a SHA-256 hash of the source. With `--quote`
   or `--symbol` it also stores the part the fact rests on; edits to other parts then leave the fact valid.
   Prose (Markdown, text, HTML) is normalised by collapsing whitespace, so rewrapping a document is not
   a change. Code and config files (`.py`, `.yaml`, `.json`, `.toml`, `.sh`, ...) keep their line layout:
   only line endings and trailing whitespace are normalised, so an indentation change is a real change.
   Remembering a fact from a source whose content changed since the last check refreshes the hash first,
   so the new fact is current instead of being flagged stale by the next `check`.
2. `check` re-hashes every file and URL source. If a hash differs (or the file is gone), every fact
   from that source becomes **stale**, and staleness spreads to everything built on it. A URL that
   cannot be fetched right now is reported as `unreachable` and left as it was: a network blip is not a change.
3. Stale means "re-check this", not "wrong". An agent re-reads the source and calls `verify`:
   - `still_true=true`: the fact is valid again, and so is everything that was only stale because of it.
   - `still_true=false`: the fact is contradicted. The agent records what the source says now and
     contradicts the assumptions it disproves. Only then do decisions become invalid and tasks reopen.

`check` runs when something calls it: the session-start hook, an agent, `plumbline check` in a script
or CI. Nothing watches files in the background. Facts from user statements have no hash and only
change status through `verify`.

### 3.3 Statuses

| Node | Status | Meaning |
| --- | --- | --- |
| Fact, Assumption | `unverified` | Recorded but never checked (user statements, new assumptions). |
| | `valid` | Checked, or read from a file that hasn't changed. |
| | `stale` | Its source, or something it rests on, changed. Re-check before use. |
| | `contradicted` | Known to be false. Never use. |
| | `superseded` | Output of work that was redone; replaced by the new output. |
| Decision | `valid` | Everything it rests on holds. |
| | `at_risk` | Something it rests on is stale and being re-checked. |
| | `invalid` | Something it rests on was contradicted. Re-plan. |
| | `superseded` | Replaced by a new decision. |
| Task | `open`, `claimed`, `done` | The usual life cycle. |
| | `reopened` | It was done (or in progress), but the decision it implements became invalid. |
| | flag `at_risk` | What it rests on is being re-checked; its status is unchanged. |

### 3.4 What happens when the world changes

```text
source file changes
  └─ check ─────────────► fact stale ─► assumptions stale ─► decisions at_risk, tasks at_risk
                           (nothing is reopened; a re-check is queued)
re-check: still true ───► everything restored, no rework
re-check: false ────────► fact contradicted ─► contradict(new fact, assumption)
                           ─► dependent decisions invalid
                           ─► done/claimed tasks reopened (open tasks stay open)
                           ─► tasks under an invalid decision are blocked until it is re-planned
re-plan ────────────────► decide(…, supersedes=old) moves the tasks to the new decision
                           ─► the reopened tasks are redone; their old outputs become superseded
```

Rules worth knowing:

- **Stale never reopens work.** An editorial change to a source costs one re-check and no rework.
- **Root cause first.** `next_step` offers the fact whose own source changed before the beliefs
  that are only stale because of it. Re-confirming the root clears everything above it at once.
- **Blocked until re-planned.** A task that implements an invalid decision is not offered to anyone,
  so nobody redoes work against a decision that is already wrong.
- **New nodes inherit trouble.** An assumption supported by a contradicted fact starts out stale; a
  decision resting on a contradicted assumption starts out invalid.
- **Everything is logged.** Every status change writes a Change node with its cause, so `why` can
  show the full story and the viewer can replay it.

### 3.5 The store file

- One `.rl` file holds everything. Commit it, copy it, hand it over.
- **One writer at a time.** Relate lets only one process open a `.rl` file. While the MCP server runs,
  it owns the store; the CLI on the same file fails with "held by another process".
- **Portable sources.** A store remembers its source root relative to its own location, so file
  sources resolve after the store and project are moved or cloned. `--root` overrides it.
- **Read-only inspection.** `--read-only` opens a store without writing a byte.

---

## 4. Memory for one coding agent

### 4.1 By hand, with the CLI

Set the store once per shell (or pass `--store` every time):

```bash
mkdir -p .plumbline && export PLUMBLINE_STORE=.plumbline/memory.rl
plumbline init
plumbline remember "Auth uses JWT bearer tokens (HS256)" --from src/auth.py
plumbline remember "The team prefers pytest" --user "we use pytest here"
```

```text
Remembered f-1: Auth uses JWT bearer tokens (HS256)
Remembered f-3: The team prefers pytest
```

Someone changes `src/auth.py` to use session cookies. The next check:

```bash
plumbline check
```

```text
1 source(s) changed: src-2
  now stale:   f-1
  now at risk: -
Nothing was reopened.
Stale memories (re-read the source, then `plumbline verify <id> --true/--false`):
  f-1: Auth uses JWT bearer tokens (HS256)  [src/auth.py]
```

Recall now warns instead of answering:

```bash
plumbline recall "auth tokens"
```

```text
f-1      Fact       [stale] Auth uses JWT bearer tokens (HS256)  <- file:src/auth.py
         ! STALE: something this rests on changed. Re-check before relying on it.
```

Re-read the file, record the result, and remember the corrected fact:

```bash
plumbline verify f-1 --false --note "src/auth.py now uses session cookies"
plumbline remember "Auth uses server-side session cookies" --from src/auth.py
plumbline why f-1
```

```text
Why f-1:

  f-1      Fact        [contradicted] Auth uses JWT bearer tokens (HS256)
  src-2    Source      file: src/auth.py

  Dependencies:
    f-1 -FROM-> src-2

  History (newest first):
    #7     f-1      status: stale -> contradicted (refuted)
    #6     f-1      status: valid -> stale (source_changed because of src-2)
    #5     src-2    hash: 0159…9e5a -> b59e…7141 (source_changed)
```

`plumbline check --fail-on-stale` exits with code 1 while anything is stale, which is useful in CI or
a pre-commit hook.

### 4.2 With Claude Code (or any MCP client)

```bash
pip install /path/to/plumbline
mkdir -p .plumbline .claude/skills/plumbline
cp /path/to/plumbline/skill/SKILL.md .claude/skills/plumbline/SKILL.md
cp /path/to/plumbline/skill/hooks/session-start.sh /path/to/plumbline/skill/hooks/pre-edit.py .plumbline/
claude mcp add plumbline -- plumbline --store .plumbline/memory.rl serve-mcp
```

Then add the `SessionStart` hook from
[`skill/claude-settings.example.json`](../skill/claude-settings.example.json) to
`.claude/settings.json`:

```json
{ "hooks": { "SessionStart": [ { "hooks": [
  { "type": "command", "command": "bash \"$CLAUDE_PROJECT_DIR/.plumbline/session-start.sh\"" } ] } ] } }
```

What happens then:

- **At session start** the hook runs `plumbline check` and puts the result (changed sources, stale
  memories and their files) into the agent's context. If the MCP server already holds the store, the
  hook tells the agent to call the `check` tool instead. Without a store the hook prints nothing.
- **During the session** the skill tells the agent to `remember` with sources, `recall` before
  answering from memory, never present stale or contradicted memories as true, and `verify` after
  re-reading a source.
- **Sharing.** Commit `.plumbline/memory.rl` and the whole team shares the memory.

Any MCP client works the same way; the server command is
`plumbline --store .plumbline/memory.rl serve-mcp` (stdio). For VS Code (agent mode),
see [VSCODE.md](VSCODE.md).

### 4.3 Block edits that rest on a weak belief

An agent can ignore advice in its context. The `PreToolUse` hook in
[`skill/claude-settings.example.json`](../skill/claude-settings.example.json) refuses the edit instead, but only
for files that depend on the belief in question:

```bash
plumbline assume "Sessions stay under 8 hours" --supported-by f-1 --affects src/auth/ --affects "migrations/*.sql"
plumbline affects d-6 src/billing.py          # or later; no files clears the list
plumbline guard                               # what is blocked now, and why
```

| What the file depends on | Edit |
| --- | --- |
| A stale fact or assumption | blocked until `verify` |
| An invalid decision | blocked until it is replaced with `decide --supersedes`, which takes over its files |
| An unverified assumption with no evidence left, lost evidence, or only copies of one source (needs `keystone`) | blocked until `verify`, or an independent source |
| An unverified assumption with a single source | allowed |
| A verified belief, or nothing declared | allowed |

Patterns are relative to the project root: `*` stays within a folder, `**` crosses folders, and a trailing `/`
means everything below. The verdict is kept in `<store>.guard.json`, written by whichever process holds the
store, so the hook works while the MCP server runs and needs nothing but Python 3.

Limits: a changed source counts only after `check` has seen it. The hook covers the editing tools, not shell commands
that write files. With a shared server on another machine there is no local guard file, so nothing is blocked.

---

## 5. A team of agents

### 5.1 Start a shared server

```bash
plumbline --store team.rl serve-mcp --transport http --port 8765
```

```text
Plumbline MCP server: http://127.0.0.1:8765/mcp  (store team.rl)
Live graph view: http://127.0.0.1:8765/viewer
```

The server listens on `127.0.0.1` only. Every agent connects to `/mcp`. The server is the only
process that opens the store, so agents never conflict on the file; inside the server, every
operation is a transaction under one lock, so claims are atomic and no write is lost.

### 5.2 The agent loop

Each agent repeats:

1. `next_step(agent="worker-1")`: returns **one** item, already claimed for this agent, with an
   `action` (`redo_task`, `verify`, `do_task` or `idle`) and a `context`.
2. Do exactly that item.
3. Finish it: `complete(agent, task, outputs=[…])` for a task, `verify(id, still_true, note)` for a
   re-check (plus `remember` / `contradict` / `note` if the source says something new).
4. Repeat until `idle`; then wait and ask again later.

`next_step` order: reopened tasks first, then re-checks (root causes first, then whatever has the
most riding on it), then open tasks whose dependencies are done. `accept=["verify"]` or
`accept=["do_task", "redo_task"]` restricts an agent to a role.

A minimal agent in Python, using the MCP SDK:

```python
import asyncio
from mcp import Client

async def worker(name: str):
    async with Client("http://127.0.0.1:8765/mcp") as c:
        while True:
            step = (await c.call_tool("next_step", {"agent": name, "accept": ["redo_task", "do_task"]})).structured_content
            if step["action"] == "idle":
                break
            ctx = step["context"]                 # why it is up, sources, notes, previous output …
            deliverable = f"done: {step['text']}" # your model or code does the real work here
            await c.call_tool("complete", {"agent": name, "task": step["id"], "outputs": [deliverable]})

asyncio.run(worker("worker-1"))
```

### 5.3 What `next_step` hands out

```json
{
  "action": "redo_task", "agent": "worker-1", "id": "t-32", "kind": "Task",
  "text": "Write the Graphly operator values for Atlas", "until": 1796000412.0,
  "context": {
    "reason": "Reopened. a-18 \"DBX stays open source\" was contradicted by f-87 \"DBX 5.0 is source-available, not OSI open source\". This task used to implement d-27 \"Recommend DBX for Atlas\", which d-97 now replaces: redo it for the new decision.",
    "implements": {"id": "d-97", "text": "Recommend Graphly for Atlas", "status": "valid"},
    "depends_on": [],
    "sources": ["brief.md", "docs/graphly/LICENSE.md", "docs/graphly/features.md"],
    "previous_output": ["Done: Write the DBX Helm values for Atlas"],
    "notes": [{"id": "note-96", "about": "a-18", "by": "researcher",
               "text": "DBX 5.0 is source-available, not OSI open source (re-read docs/dbx/LICENSE.md)"}]
  },
  "notices": []
}
```

For a re-check, `context` has `reason` ("Its source changed …", "Something it rests on changed …",
"Never checked; N items depend on it"), `sources`, `rests_on` and `assumptions_resting_on_it` (for a
fact: the assumptions to contradict if it turns out false).

### 5.4 Notices: being told to stop

If a task is reopened while an agent holds it, the agent gets a notice:

```text
[reopened] STOP: t-4 was reopened while you held it. It rests on t-4 "Write config" -> d-3 "Use DBX"
-> a-1 "DBX stays OSS"; a-1 was contradicted by f-6 "DBX went BSL". Your claim was released and
anything you complete for it now is discarded. Ask next_step for new work.
```

- Notices arrive **attached to the agent's next tool result, whatever the tool** (`"notices": […]`),
  and in `next_step`. `notices(agent)` fetches them explicitly. Each notice is delivered once.
- A late `complete` for a reopened task returns `{"status": "discarded", "reason": …}` instead of an
  error (once; a second late completion is an error).
- When a task the agent holds goes at risk, it gets an `at_risk` heads-up: finish, but expect a
  re-check.

### 5.5 Notes: telling the others

```text
note(agent="researcher", about="a-18", text="LICENSE.md now requires a commercial agreement for production use")
release(agent="worker-1", id="t-35", note="Half done: replicas decided, storage class open")
```

A note on a node reaches whoever works on that node **or on anything resting on it** (it shows up in
`next_step`'s `context.notes`), the Analyst's re-plan, and the viewer's side panel.

### 5.6 Claims and leases

- `next_step` and `claim` hold an item for `lease_seconds` (default 300).
- **Every tool call by an agent renews all of its claims**, so a long model turn does not lose its
  item. An agent that crashes stops calling; its lease expires and the item goes back to the pool.
- `release(agent, id)` gives an item back immediately.

### 5.6b Questions, handoffs, lessons and trust

- **Questions.** `ask(text, about=[…], blocks=[task ids])` records something only someone else can settle.
  A task with an open question on it is not offered by `next_step` and cannot be claimed. `answer(question,
  text=…, files=…)` records the answer as a fact (or points at an existing one with `fact=`) and releases the
  tasks; `dismiss_question` closes one that no longer matters. `questions` lists what is open, and an agent
  that gets `idle` from `next_step` also gets `open_questions`, so waiting work does not look like no work.
- **Handoffs.** `handoff(agent, summary, about=[…])` leaves a summary for whoever comes next; `handoffs(limit)`
  returns the latest, newest first. The session-start hook prints the latest one and the open questions.
- **Lessons.** `lesson(tried, outcome, files=…)` records a dead end with the sources that explain it. Search
  with `recall(query, kinds=["Lesson"])` before trying something. A lesson goes stale when its source changes:
  the bug may be fixed, so it is a re-check, not a ban.
- **Trust.** `remember` and `verify` take `confidence` (0 to 1); `agent` records who. `recall` and `why` show
  `by`, `confidence`, `verified_by` and `verified_at` when they are set, so an agent can weigh two memories that
  disagree. Nothing acts on confidence by itself: it is information for the agent.
- **Decisions.** `decide(..., rationale=…, alternatives=[…])` keeps why a choice was made and what was rejected.
  A task's context from `next_step` includes both for the decision it implements.

### 5.7 Agent identity

Every tool takes an `agent` argument. On a trusted machine that is enough. To pin a connection to one
agent, send the HTTP header `X-Plumbline-Agent: worker-1`; the server then acts as that agent for every
call on that connection and refuses any other `agent` value.

### 5.8 Planning tools

| Tool | Use |
| --- | --- |
| `assume(text, supported_by=[fact ids])` | Record an assumption. |
| `decide(text, rests_on=[ids], supersedes=old)` | Record a decision; `supersedes` replaces an invalid one and moves its tasks over (logged). |
| `add_task(text, implements, depends_on=[task ids])` | Add work. |
| `contradict(fact, assumption)` | A new fact disproves an assumption. |
| `retitle(id, text)` | Re-word a task, decision, assumption or fact (logged). Re-checks nothing. |
| `riskiest(n)` | Unchecked assumptions ranked by how much depends on them: check these first. |
| `audit()` | Read-only report of what cannot be trusted right now; resolved history is marked and does not make the store unclean. |

---

## 6. Inspecting a store

### 6.1 From the command line

```bash
plumbline --store team.rl --read-only status          # counts by status, tasks at risk
plumbline --store team.rl --read-only audit           # unresolved beliefs, invalid decisions, broken work
plumbline --store team.rl --read-only why t-32        # what it rests on, down to sources, and its history
plumbline --store team.rl --read-only recall "license" --kind Decision
plumbline --store team.rl --read-only riskiest -n 5
plumbline --store team.rl --read-only export -o graph.json
```

Add `--json` to any command for machine-readable output. Over MCP, `query(cypher)` runs read-only
Cypher (writes are refused, and the transaction is rolled back regardless).

### 6.2 The graph viewer

```bash
plumbline --store team.rl --read-only view            # writes team.html next to the store and opens it
plumbline --store team.rl --read-only view -o graph.html --no-open
```

The page is one self-contained file: no server, no internet. With a running HTTP server, the same
view is live at `http://127.0.0.1:8765/viewer` (press **Live** to refresh every 2 seconds).

How to read it:

- **Columns**: Sources → Facts → Assumptions → Decisions → Tasks. Edges point from a node to what it
  rests on; a dashed red edge is a contradiction.
- **Colour bar and status** on each card: green OK, grey unchecked/open/superseded, blue claimed,
  amber stale or at risk, red contradicted/invalid/reopened. `✎2` means two notes.
- **Legend** at the top: counts per status group at the selected point in time.
- **Hover** a card to highlight its chain; **click** to pin it. The side panel shows its status,
  notes, what it rests on, what rests on it, and its history (later changes greyed out). `Esc` or ×
  closes it.
- **Overview** (nothing selected): what needs a re-check or redo right now, what is known to be
  wrong, and the key events. Click an event to jump there.
- **Timeline**: drag the slider or press **Replay** to watch the change spread. Coloured dots mark
  key events (amber: source changed, red: refuted/contradicted, blue: re-planned); click one to jump.
- **Find a node…**: type an id or text; matches are outlined, `Enter` selects the first.
- **Outputs**: show the facts workers recorded as task outputs (hidden by default).
- **Fit / − / +**: zoom. Text is never shrunk below a readable size; the graph scrolls instead.

---

## 7. Demos, benchmark and recorded runs

| Command | What it shows |
| --- | --- |
| `plumbline demo` | Three agents choose a database; one vendor changes its license; 2 tasks reopen, 6 stay done. Scripted, no model, about 3 s. Checked against the ground truth in `demo/scenario.yaml`. |
| `plumbline demo --research` | A research team chooses a battery cell; a corrected paper changes the thermal result; 2 tasks reopen, 6 stay done. Scenario in `demo/research/scenario.yaml`. |
| `plumbline demo --research --agents mock --serve 8765` | The research scenario with narrated offline agents and the live graph view. |
| `plumbline demo --software` | A software team's route layer is done when Routely 3.0 removes `request.path_params`; only the routes and contract tests reopen. Scenario in `demo/software/scenario.yaml`. |
| `plumbline demo --solo` | A coding agent's memory of `src/auth.py` goes stale when a teammate edits it; runs the real session-start hook. |
| `plumbline demo --agents rule` | The same scenario through the full agent harness (MCP, parallel agents, prompts) with an offline rule-based model. |
| `plumbline demo --agents mock --serve 8765` | **For showing Plumbline without Claude.** The same harness with an offline mock model that narrates each step, takes a short simulated "thinking" time (so the agents visibly work in parallel) and hands in realistic deliverables. Every action is printed as it happens, colour-coded per agent, and the live graph view runs at `http://127.0.0.1:8765/viewer` (press **Live**). About 35 s; `--pace 0.3` makes it faster, `--pace 2` slower. The viewer stays up after the run until Ctrl+C (`--no-wait` stops it at once). |
| `plumbline demo --agents llm --record` | Live Claude agents (Researcher, Analyst, two Workers) in parallel; records the run to `demo/recordings/`. Needs `ANTHROPIC_API_KEY`. |
| `plumbline demo --replay` | Plays a recorded run back byte for byte, no key needed; falls back to the scripted run while no recording exists. |
| `plumbline demo --scenario bench/scenarios/price-change.yaml` | Any scenario file. |
| `python examples/langgraph/plumbline_team.py --all` | The same **LangGraph** team with three memories (LangGraph's store, redo-everything, Plumbline) through the license change and an editorial fix; prints what each got right and what it cost. Needs `pip install '.[langgraph]'`. See [examples/langgraph](../examples/langgraph/README.md). |
| `plumbline bench` | Six scripted changes (five vendor/license, one research) plus 50 random graphs: redo-nothing vs redo-everything vs Plumbline. Writes `bench/results.md`. |
| `python bench/perf.py` | `check` plus propagation on a 10,000-node graph. |

**Giving a demo without Claude.** Open two windows: in one, run
`plumbline demo --agents mock --serve 8765`; in the other, open `http://127.0.0.1:8765/viewer` and press
**Live**. The terminal shows each agent's narration (💬), the item it was handed (▶) and every tool call
(↳); the viewer shows the graph change as it happens: everything turns green, the license change turns
the DBX branch amber, the re-check turns it red, the Analyst re-plans, and the two tasks turn green
again under Graphly. Afterwards, drag the timeline back or press **Replay**. The mock's deliverables come
from the `deliverables` block in `demo/scenario.yaml`. `--trace` adds the same live output to
`--agents rule` and `llm` (on by default for `mock` and `llm`).

**Live runs.** Models default to `claude-opus-5-5` at effort `medium`. Choose per role with
`PLUMBLINE_MODEL_RESEARCHER`, `PLUMBLINE_MODEL_WORKER`, `PLUMBLINE_MODEL_ANALYST` (or `PLUMBLINE_MODEL` for all)
and `PLUMBLINE_EFFORT`. Prompts are cached. Transcripts are written to `<workdir>/transcripts/`, and the
run ends with a line of statistics (model calls, tool calls, errors, unresolved or interrupted turns,
calls spent re-checking and redoing work).

**Recordings.** A recording is two files: `<name>.jsonl` (every model request's hash and response) and
`<name>.order.json` (which agent touched the graph when). Replay refuses to continue if the code now
asks something different (`ReplayMismatch`) or the agents want a different order
(`ReplayOrderMismatch`); re-record after changing prompts, tools or the scenario.

**Writing a scenario.** A scenario file lists `facts` (with `source` files), `assumptions`,
`decisions`, `tasks`, the `change` (a file copied over a source), the `recheck` verdicts (what a
careful agent concludes), the `replan`, and the `expected` result. A variant can inherit everything
with `base: ../../demo/scenario.yaml` and override only what differs; see `bench/scenarios/`. Write
`expected` (and, for the benchmark, `truly_affected`) **before** running it.

Two scenario knobs make a scenario independent of the database demo:
`source_dir` names the folder copied to `docs/` (default `vendor-docs`), and `mission` is the
project context inserted into the agents' system prompt. `demo/research/scenario.yaml` uses
`source_dir: papers` and a battery-research mission; `demo/software/scenario.yaml` uses
`source_dir: project-docs` and a software-engineering mission.

---

## 8. Reference

### 8.1 CLI

Global options go **before** the command: `plumbline [--store FILE] [--root DIR] [--json] [--read-only] <command> …`

| Command | Arguments | Does |
| --- | --- | --- |
| `init` | | Create the store. |
| `remember TEXT` | `--from PATH`, `--url URL`, `--user STATEMENT`, `--derived FACT_ID` (all repeatable), `--quote TEXT` or `--symbol NAME` (with one file or URL), `--origin DOI/URL/NAME`, `--agent NAME`, `--confidence 0..1` | Store a fact with its sources. |
| `lesson TRIED OUTCOME` | same source options as `remember`, `--agent`, `--confidence` | Record a dead end. |
| `ask TEXT` | `--about ID …`, `--blocks TASK_ID …`, `--agent NAME` | Record an open question. |
| `answer ID [TEXT]` | `--fact FACT_ID`, `--from/--url/--user`, `--agent NAME` | Answer a question with a new or an existing fact. |
| `dismiss ID` | `--reason TEXT`, `--agent NAME` | Close a question that no longer matters. |
| `questions` | `--all` | List open questions (or all of them). |
| `handoff SUMMARY` | `--agent NAME` (required), `--about ID …` | Leave a summary for the next agent. |
| `handoffs` | `--limit N` (3) | Show the latest handoffs. |
| `recall QUERY` | `--limit N` (5), `--kind Fact\|Assumption\|Decision\|Task\|Note` (repeatable; default: the first three) | Search; stale or wrong hits carry a warning. |
| `check` | `--fail-on-stale` | Re-hash sources; list what went stale and what is still stale. |
| `verify ID` | `--true` or `--false`, `--note TEXT`, `--agent NAME`, `--confidence 0..1` | Record a re-check. |
| `why ID` | `--history N` (20) | Dependency chain to the sources, plus history. |
| `status` | | Counts by status; tasks at risk. |
| `audit` | | Read-only health report: unresolved beliefs, invalid decisions, superseded basis, broken tasks, missing sources. |
| `riskiest` | `-n N` (5) | Unchecked assumptions by exposure. |
| `next` | `--agent NAME`, `--lease SECONDS` (300) | Claim and show the next step for an agent. |
| `claim ID` | `--agent NAME`, `--lease SECONDS` | Claim a task or re-check. |
| `release ID` | `--agent NAME`, `--note TEXT` | Give up a claim. |
| `complete ID` | `--agent NAME`, `--output TEXT` (repeatable) | Finish a claimed task. |
| `assume TEXT` | `--supported-by FACT_ID …` | Record an assumption. |
| `decide TEXT` | `--rests-on ID …`, `--supersedes ID`, `--rationale TEXT`, `--alternative TEXT` (repeatable) | Record a decision. |
| `add-task TEXT` | `--implements DECISION`, `--depends-on TASK …`, `--affects PATH` (repeatable; also on `assume` and `decide`) | Add a task. |
| `affects ID [PATH …]` | | Say which files depend on a node; no paths clears the list. |
| `guard` | | List the files that must not be edited yet, and why. |
| `contradict FACT ASSUMPTION` | | A fact disproves an assumption. |
| `note ID TEXT` | `--agent NAME` | Leave a note on a node. |
| `notices` | `--agent NAME`, `--peek` | Show (and mark read) unread notices. |
| `retitle ID TEXT` | | Re-word a task, decision, assumption or fact. |
| `forget ID` | | Erase a fact, note, question or handoff for good; what rested on a fact goes stale. |
| `export` | `-o FILE` | The graph as JSON. |
| `view` | `-o FILE`, `--no-open` | Write the graph viewer page and open it. |
| `serve-mcp` | `--transport stdio\|http`, `--port N` (8765) | Start the MCP server. |
| `demo` | `--solo`, `--agents scripted\|rule\|mock\|llm`, `--pace X`, `--serve PORT`, `--no-wait`, `--trace`, `--record`, `--replay`, `--recording FILE`, `--scenario FILE`, `--workdir DIR`, `--quiet` | Run a scenario. |
| `bench` | `--graphs N` (50), `--no-write` | Run the benchmark. |

### 8.2 MCP tools

Every tool also accepts `agent` (renews that agent's claims and attaches its notices). `?` marks optional parameters.

| Tool | Parameters | Returns |
| --- | --- | --- |
| `remember` | `text`, `files?`, `urls?` (http/https only), `user?`, `derived_from?`, `agent?`, `confidence?` | `{id}` (the existing fact when the same text and sources are already remembered) |
| `lesson` | `tried`, `outcome`, `files?`, `urls?`, `user?`, `derived_from?`, `agent?`, `confidence?` | `{id}` |
| `ask` | `text`, `about?`, `blocks?`, `agent?` | `{id}` |
| `answer` | `question`, `text?` or `fact?`, `files?`, `urls?`, `user?`, `agent?` | `{id, status, answer, unblocked}` |
| `dismiss_question` | `question`, `reason?`, `agent?` | `{id, status, unblocked}` |
| `questions` | `status?` (`open`; also `answered`, `dropped`) | `{results: [{id, text, status, by?, about, blocks, answer}]}` |
| `handoff` | `agent`, `summary`, `about?` | `{id}` |
| `handoffs` | `limit?` (3) | `{results: [{id, text, by, at, about}]}` |
| `recall` | `query`, `limit?` (5), `kinds?` (default Fact, Assumption, Decision; also Task, Note, Question, Handoff, Lesson) | `{results: [{id, kind, text, status, score, sources, rests_on?, by?, confidence?, verified_by?, verified_at?, rationale?, alternatives?, warning?}]}` (notes, questions and handoffs carry `about`) |
| `check` | | `{changed_sources, stale, at_risk, unreachable?}` |
| `verify` | `id`, `still_true`, `note?`, `agent?`, `confidence?` | `{id, status, cleared}` or `{…, invalidated, reopened}` / `{…, stale}` |
| `why` | `id`, `history_limit?` (20) | `{chain, edges, history, history_total}` |
| `assume` | `text`, `supported_by?`, `affects?` | `{id}` |
| `affects` | `id`, `files` | `{id, affects}` |
| `decide` | `text`, `rests_on`, `supersedes?`, `rationale?`, `alternatives?`, `affects?` | `{id}` |
| `add_task` | `text`, `implements`, `depends_on?`, `affects?` | `{id}` |
| `contradict` | `fact`, `assumption` | `{invalidated, reopened, untouched_open}` |
| `next_step` | `agent`, `lease_seconds?` (300), `accept?` | `{action, id, kind, text, until, context, notices}` or `{action: "idle", notices}` |
| `claim` | `agent`, `id`, `lease_seconds?` | `{claimed, until}` or `{claimed: false, reason}` |
| `release` | `agent`, `id`, `note?` | `{released}` |
| `complete` | `agent`, `task`, `outputs?` | `{status: "done", outputs}` or `{status: "discarded", reason}` |
| `note` | `agent`, `about`, `text` | `{id, about}` |
| `notices` | `agent` | `{notices: [{id, kind, about, text, cause}]}` |
| `retitle` | `id`, `text` | `{id, text}` |
| `forget` | `id` (a fact, note, question or handoff) | `{id, forgotten, stale, at_risk}` |
| `riskiest` | `n?` (5) | `{results: [{id, text, status, exposure}]}` |
| `status` | | `{counts, tasks_at_risk}` |
| `audit` | | `{clean, counts, beliefs, invalid_decisions, superseded_live, broken_tasks, missing_sources}` (read-only) |
| `query` | `cypher`, `parameters?` | `{rows}` (read-only) |

Errors (unknown id, refused claim, write in `query`) come back as tool errors with a readable message.
HTTP extras: `GET /viewer` (live graph view), `GET /export.json`, `GET /health`.

### 8.3 Python API

```python
from plumbline import Plumbline

rx = Plumbline("plumbline.rl")                     # root=…, read_only=True, clock=… (tests)
f = rx.remember("DBX is Apache-2.0", [rx.file("docs/dbx/LICENSE.md")])   # also rx.url(…), rx.user(…), "f-1"
a = rx.assume("DBX stays open source", supported_by=[f])
d = rx.decide("Recommend DBX", rests_on=[a])
t = rx.add_task("Write DBX setup config", implements=d)

rx.check()                                   # {changed_sources, stale, at_risk}
rx.verify(f, still_true=False, note="…")
rx.contradict(new_fact, a)
rx.why(t, history_limit=20); rx.recall("license", kinds=["Decision"])
step = rx.next_step("worker-1", lease=300, accept=["do_task"])
rx.complete("worker-1", t, ["values.yaml with 3 replicas"])
rx.note("researcher", a, "…"); rx.notices("worker-1"); rx.heartbeat("worker-1")
rx.riskiest(5); rx.exposure(a); rx.status(); rx.get(t)
rx.store.export(); rx.store.fingerprint()
rx.close()
```

Every method is one transaction; `PlumblineError` is raised for invalid requests.

### 8.4 Environment variables

| Variable | Used by | Meaning |
| --- | --- | --- |
| `PLUMBLINE_STORE` | CLI, hook | Default store file (CLI default `./plumbline.rl`, hook default `.plumbline/memory.rl`). |
| `PLUMBLINE_ROOT` | CLI | Default `--root`. |
| `PLUMBLINE_BIN` | hook | Command that runs the CLI (default `plumbline`). |
| `ANTHROPIC_API_KEY` | live agents | API key for `--agents llm`. |
| `PLUMBLINE_MODEL`, `PLUMBLINE_MODEL_<ROLE>` | live agents | Model for all agents / one role (`RESEARCHER`, `WORKER`, `ANALYST`). |
| `PLUMBLINE_EFFORT` | live agents | Effort level (default `medium`). |
| `PLUMBLINE_REPO` | demo, bench | Where `demo/`, `bench/`, `examples/`, `skill/` live (default: next to the package, else the current directory). |
| `PLUMBLINE_RANDOM_EXAMPLES` | tests | Random graphs in the propagation test (default 100; CI runs 500). |

### 8.5 Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Success. |
| 1 | `check --fail-on-stale` found stale memory; a demo or benchmark did not match its expected result. |
| 2 | Invalid request (unknown id, wrong kind, refused operation); the message says why. |
| 5 | The store is held by another process (usually the MCP server). |

### 8.6 Files

| Path | What |
| --- | --- |
| `*.rl` | A store. One file; commit it to share memory. |
| `demo/plumbline-demo.rl`, `demo/plumbline-demo.html` | The demo store after a full run, and its graph view. |
| `demo/world/` | The project files the demo store's sources point to. |
| `demo/recordings/*.jsonl`, `*.order.json` | Recorded agent runs. |
| `<workdir>/transcripts/transcripts.json` | Every agent conversation of a harness run. |
| `bench/results.md` | Benchmark results. |

---

## 9. Troubleshooting

**"… is held by another process"** (exit code 5). Only one process may open a store. Stop the MCP
server, or use its tools instead of the CLI. Inspection with `--read-only` is also refused while a
writer holds a `.rl` file.

**Everything went stale after moving the project.** The store looks for sources relative to its saved
root. Move the store together with the project, or pass `--root` pointing at the project.

**A memory never goes stale.** It has no file or URL source (user statements and `--derived` facts
only change through `verify` or through what they derive from), or nobody ran `check`.

**A task is never offered.** It depends on a task that isn't done, or it implements an invalid
decision and waits for a re-plan (`decide(…, supersedes=…)`). `why <task>` shows which.

**`complete` says "does not hold a live claim".** The lease ran out (no calls for `lease` seconds) and
someone else took the task, or the agent name differs from the one that claimed it.

**`ReplayMismatch` / `ReplayOrderMismatch`.** The recording no longer fits the code: prompts, tools,
the scenario or the engine changed since it was recorded. Re-record with `--agents llm --record`.

**A query is refused as "read-only".** `query` rejects write clauses; change the graph with the
Plumbline tools.

**The committed demo files are out of date** (a test in `tests/e2e/test_frozen.py` fails). Run
`python scripts/freeze_demo.py`.

---

## 10. Limits

- Plumbline only catches what was recorded. A fact without a source, or a dependency nobody recorded,
  is invisible to it. Recording assumptions with their supporting facts is the agents' job.
- A changed hash only says *that* a source changed. Whether the change matters is decided by the
  re-check.
- Confidence is recorded, never acted on: staleness does not depend on it, and two facts that disagree are
  not detected unless an agent compares them. Questions and handoffs do not appear in the graph viewer.
- Sources are files, http(s) URLs and user statements; there is no file watcher (run `check`).
- A source is a whole file or page: any edit makes everything that came from it stale, even if the
  edit is far from the fact. At most 5 MB of a page is read.
- `forget` erases a fact's text, history and notes, but flagged dependents keep their own text, and a
  fact copied into another fact's text or into a file is not found.
- One store per process; the HTTP server listens on localhost and has no authentication beyond the
  optional `X-Plumbline-Agent` binding.
