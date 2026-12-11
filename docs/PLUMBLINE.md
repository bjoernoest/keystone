# Plumbline: the memory layer (reference)

**Agent memory that knows when it is stale, and exactly what to redo.** Built on
[Relate by Neo4j](https://relatedb.ai) for the Relate by Neo4j Hackathon.

Agents store facts, the world changes underneath them, and they keep answering from
outdated memory. Plumbline links every memory to the sources and assumptions it rests on,
so one change reaches everything that depends on it, and nothing else.

- **Stale detection.** Sources (files, URLs, user statements) are hashed. When one
  changes, every memory built on it is flagged for a re-check.
- **Propagation.** A contradicted assumption invalidates every dependent decision at any
  depth and reopens exactly the affected tasks. Everything else stays done.
- **Verify first.** Unchecked and stale beliefs are ranked so the root cause with the most
  riding on it is re-checked first.
- **Next step.** In a swarm, agents coordinate through the graph: `next_step()` tells each
  agent what to do, so the LLM does the work and the graph decides the order.

**For whom:** developers whose coding agents keep notes that go stale (solo mode, one
MCP server per project), and builders of multi-agent systems who need shared state and
re-planning (swarm mode, one shared server).

**Using it:** the [manual](docs/MANUAL.md) covers the concepts, solo and team workflows, the graph
viewer, and a full CLI, MCP and Python reference. Using VS Code (Copilot agent mode)? See the
[VS Code guide](docs/VSCODE.md).

## Quick start

Python 3.11 or newer. From a fresh clone (about a minute on a normal connection):

```bash
python -m venv .venv && . .venv/bin/activate
pip install .
plumbline demo --replay       # the swarm scenario, no API key needed
plumbline demo --research     # a research team re-plans after a corrected paper, 2 of 8 tasks redone
plumbline demo --software     # a framework upgrade reopens only the routes and tests built on its API
plumbline demo --solo         # a coding agent's memory goes stale when a teammate edits a file
plumbline demo --agents mock --serve 8765   # watch a narrated agent team live (offline mock, no Claude)
plumbline --store demo/plumbline-demo.rl --read-only view   # open the committed graph in a browser
```

**One writer per store.** Relate allows one process to hold a `.rl` file for writing. If
`plumbline serve-mcp` is running, other CLI commands on the same store exit with code 5; use the
server's MCP tools instead (or `--read-only` to inspect). Stop the server before running `plumbline check`
directly against that file.

What `plumbline demo` shows (three agents choose a database for a fictional project; one
vendor quietly changes its license):

```text
3. Agents work via next_step. riskiest() ranks a_dbx_oss first (exposure 4); it is re-checked first.
4. The world changes: DBX publishes release 5.0 under a source-available license.
5. plumbline check: stale f_dbx_license, a_dbx_oss; at risk d_eval_dbx, d_rec, t_dbx_deploy, t_dbx_schema. Nothing reopened yet.
6. researcher re-checks f_dbx_license and finds: "DBX 5.0 is source-available, not OSI open source"
7. a_dbx_oss contradicted -> invalid: d_eval_dbx, d_rec; reopened: t_dbx_deploy, t_dbx_schema
8. Analyst re-plans: d_rec_v2 "Recommend Graphly for Atlas" supersedes d_rec
9. why(t_dbx_deploy) at the moment it reopened: t_dbx_deploy -> d_rec -> d_eval_dbx -> a_dbx_oss -> f_dbx_license -> docs/dbx/LICENSE.md
```

2 tasks reopened, 6 untouched, 1 re-check: the ground truth in
[`demo/scenario.yaml`](demo/scenario.yaml), written before the first run.

`plumbline demo --research` runs the same machinery on a research team choosing a battery cell:
when an erratum corrects the thermal result, the graph reopens only the thermal validation report
and BMS configuration. Cost, supply, safety and recycling work stays done. Ground truth is in
[`demo/research/scenario.yaml`](demo/research/scenario.yaml); add `--agents mock --serve 8765` to
watch it live, or `--agents rule` for the full offline agent harness.

`plumbline demo --software` is the software-development version: after Ledger's route layer is
done, Routely 3.0 removes `request.path_params`. Only the route implementation and its contract
tests reopen; auth, storage, Docker and OpenAPI work stays done. It lives in
[`demo/software/scenario.yaml`](demo/software/scenario.yaml).

## Why Relate, and how it is used

Relate is an embedded graph database: Cypher over a single file, no server. Plumbline uses it as
the whole memory of an agent or a team.

| Relate feature | What Plumbline does with it |
| --- | --- |
| **Single-file store (`.rl`)** | One file is the team's entire shared memory: commit it, diff its fingerprint, hand it over. [`demo/plumbline-demo.rl`](demo/plumbline-demo.rl) is the store after the full demo run. |
| Cypher 25: multi-type variable-length paths | "What depends on X" queries, e.g. `MATCH (x {id: $id})<-[:RESTS_ON\|IMPLEMENTS\|DEPENDS_ON*1..8]-(n)`. |
| `UNWIND` batches | Propagation walks the graph one frontier per query, at any depth, and writes all status changes of a propagation in four batched statements. |
| Full-text index + `SEARCH` | `recall(query)` (BM25) over facts. |
| Unique constraints | Every node has a unique `id` (shared `:R` label). |
| Explicit transactions | Every Plumbline operation is one transaction; `claim` is atomic. |
| Read-only open | `--read-only` inspects the committed store without touching a byte. |

**Storage mode: single file.** Relate allows one writer per `.rl` file, so the Plumbline MCP
server is the only process that opens the store while agents run; solo and swarm mode are the
same code. A store remembers its source root relative to its own location, so the committed
store resolves `demo/world/…` on any clone (`plumbline --store demo/plumbline-demo.rl --read-only check`
reports all sources unchanged).

**Two things we learned about Relate** (measured in [`spike/`](spike) on 1.3.0):
- Direction matters for variable-length patterns: anchoring the bound node on the left,
  `(x)<-[...*1..8]-(n)`, took 0.01 s on 10,000 nodes; the same pattern written
  `(n)-[...*1..8]->(x)` took 31 s.
- Connections are thread-affine, so the store runs every native call on one worker thread.

## What the graph models

Every dependency edge points from the dependent to what it rests on.

```cypher
(:Fact {id, text, status})-[:FROM]->(:Source {id, kind, ref, hash, checked_at})
(:Fact)-[:DERIVED_FROM]->(:Fact)
(:Assumption {id, text, status})-[:SUPPORTED_BY]->(:Fact)
(:Fact)-[:CONTRADICTS]->(:Assumption)               // a trigger, not a dependency
(:Decision {id, text, status})-[:RESTS_ON]->(:Assumption | :Decision)
(:Decision)-[:SUPERSEDES]->(:Decision)
(:Task {id, text, status, at_risk, implements})-[:IMPLEMENTS]->(:Decision)
(:Task)-[:DEPENDS_ON]->(:Task)
(:Agent {id})-[:CLAIMED {until}]->(:Task | :Assumption | :Fact)
(:Change {seq, at, field, from, to, event, undo})-[:ON]->(any node)
(:Change)-[:CAUSED_BY]->(:Source | :Fact | :Assumption | :Decision)
```

| Node | Statuses | What changes them |
| --- | --- | --- |
| Fact, Assumption | unverified, valid, stale, contradicted, superseded | source changed → stale; `verify` → valid or contradicted; outputs of redone work → superseded |
| Decision | valid, at_risk, invalid, superseded | upstream stale → at_risk; upstream contradicted → invalid; re-plan → superseded |
| Task | open, claimed, done, reopened (+ `at_risk` flag) | upstream invalid reopens done/claimed tasks; open tasks stay open |

**Stale never reopens work.** It only queues a re-check. An editorial edit to a source costs
one re-check and no rework. Tasks implementing an invalid decision are blocked until the
decision is re-planned, so nobody redoes work against a decision that is already wrong.
Every status change writes a `Change` node, so `why(id)` shows the chain down to the sources
and the full history. `audit` is the read-only health check: it reports beliefs that still have
live dependents and cannot be trusted (stale, contradicted), invalid decisions still in force,
superseded nodes that live work still rests on, tasks at risk, and missing sources. Resolved
history stays visible but does not make the store unclean.

## Benchmark

`plumbline bench` writes [bench/results.md](bench/results.md). All tasks are done when one
source changes; ground truth is hand-labelled in [`bench/scenarios/`](bench/scenarios)
before any strategy runs.

| Scenario (8 tasks) | Truly affected | Redo nothing: missed | Redo everything: wasted | Plumbline: missed / wasted | Plumbline re-checks |
| --- | ---: | ---: | ---: | ---: | ---: |
| License change | 2 | 2 | 6 | 0 / 0 | 1 |
| Price change | 2 | 2 | 6 | 0 / 0 | 1 |
| Dropped feature (fallback vendor) | 1 | 1 | 7 | 0 / 0 | 1 |
| Editorial fix | 0 | 0 | 8 | 0 / 0 | 1 |
| Unused source | 0 | 0 | 8 | 0 / 0 | 0 |
| Research: corrected thermal report | 2 | 2 | 6 | 0 / 0 | 1 |
| Software: framework API removal | 2 | 2 | 6 | 0 / 0 | 1 |
| 50 random graphs (601 tasks) | 374 | 374 | 227 | 0 / 0 | 50 |

Limit: Plumbline can only reopen work whose dependency was recorded. Recording assumptions with
their supporting facts is the agent's job (see [`skill/SKILL.md`](skill/SKILL.md)).

Performance: `python bench/perf.py` builds a 10,000-node graph; `check` plus propagation of
~1,400 changes takes about 1.8 s.

## Using it from agents (MCP)

Tools: `remember`, `recall`, `check`, `verify`, `why`, `assume`, `decide`, `add_task`,
`contradict`, `next_step`, `claim`, `release`, `complete`, `retitle`, `riskiest`, `status`, `audit`,
`note`, `notices`, `query` (read-only Cypher). Every tool returns JSON with ids and accepts `agent`.

**Solo (one coding agent, stdio):**

```bash
claude mcp add plumbline -- plumbline --store .plumbline/memory.rl serve-mcp
```

Add the agent skill and the session-start hook as described in [skill/README.md](skill/README.md):
at the start of each session the hook runs `plumbline check` and puts the stale memories into the
agent's context.

**Swarm (several agents, one graph, streamable HTTP):**

```bash
plumbline --store team.rl serve-mcp --transport http --port 8765
# agents: http://127.0.0.1:8765/mcp     live graph view: http://127.0.0.1:8765/viewer
```

**How agents talk to each other.** Only through the graph, but it talks back:
- `next_step` hands out an item *with its context*: why it is up (for a redo: which assumption
  was contradicted by which fact, and which decision replaced the old one), the files to read,
  what it rests on, notes from other agents and the previous output. No opening `why` call needed.
- **Notices.** If a task is reopened while an agent holds it, the agent is told to stop (the notice
  arrives with its next call, whatever it is) and a late `complete` is reported as `discarded`
  instead of failing. Holders of a task that goes at risk get a heads-up.
- **Notes.** `note(about, text)` leaves a message on any node; it reaches whoever works on that node
  or on what rests on it. `release(id, note=...)` hands work back with partial progress.
- **Leases renew themselves.** Every call by an agent extends its claims, so long model turns don't
  lose their item. Over HTTP, the header `X-Plumbline-Agent` binds a connection to one agent.

**LLM agents.** `plumbline demo --agents llm --record` runs the scenario with Claude
(`claude-opus-5-5` by default, per role via e.g. `PLUMBLINE_MODEL_WORKER`; set `ANTHROPIC_API_KEY`)
as Researcher, Analyst and two Workers that work **in parallel**, reach Plumbline only through MCP
and take work only from `next_step`. Prompts are cached (stable system prompt and tools per role). The graph is
seeded from the scenario; every judgment (does the assumption still hold, what the
deliverable is, what to recommend instead) is the model's. The run is recorded (model calls plus the order in
which agents touched the graph) so `plumbline demo --replay` plays the parallel run back byte for byte
without a key. *No live recording is committed yet;
until then `--replay` runs the scripted agents.* `plumbline demo --agents rule` runs the same
harness with an offline rule-based model; `plumbline demo --agents mock --serve 8765` is the version for
showing it: agents narrate what they do, take a moment to "think" so you can watch them work in
parallel, hand in realistic deliverables, and the live graph view runs at
`http://127.0.0.1:8765/viewer`. The mock is labelled as such everywhere; it makes no API calls.

## With LangGraph

[`examples/langgraph`](examples/langgraph) runs the same LangGraph agent team three times through the
license change: with LangGraph's own store, with "redo everything on any change", and with Plumbline.

| Memory | Answer after the change | Re-checks | Tasks redone | Missed / wasted | Model calls |
| --- | --- | ---: | ---: | ---: | ---: |
| plain LangGraph store | ❌ still recommends DBX | 0 | 0 | 2 missed | 1 |
| store + redo everything | ✅ Graphly | 10 | 8 | 6 wasted | 20 |
| Plumbline | ✅ Graphly, and says what it rests on | 1 | 2 | 0 / 0 | 5 |

```bash
pip install '.[langgraph]' && python examples/langgraph/plumbline_team.py --all
```

## CLI

```bash
plumbline init                                       # create the store (default ./plumbline.rl, or $PLUMBLINE_STORE)
plumbline remember "Auth uses JWT" --from src/auth.py
plumbline recall "auth"
plumbline check [--fail-on-stale]
plumbline verify f-1 --false --note "now session cookies"
plumbline why f-1
plumbline status | audit | riskiest | next --agent a1
plumbline assume | decide | add-task | contradict | claim | complete
plumbline view [-o graph.html]                       # self-contained graph view, works offline
plumbline export -o graph.json
plumbline serve-mcp [--transport http --port 8765]
plumbline demo [--solo | --agents rule|llm] [--record | --replay]
plumbline bench
```

Python API:

```python
from plumbline import Plumbline

rx = Plumbline("plumbline.rl")
f = rx.remember("DBX is Apache-2.0", sources=[rx.file("vendor-docs/dbx/LICENSE.md")])
a = rx.assume("DBX stays open source", supported_by=[f])
d = rx.decide("Recommend DBX", rests_on=[a])
t = rx.add_task("Write DBX setup config", implements=d)
report = rx.check()      # a changed LICENSE.md marks f and a stale, d and t at risk
```

## Where things live

```text
plumbline/            engine (core.py, store.py, sources.py), CLI, MCP server, demo, bench, viewer
plumbline/agents/     LLM harness, recording/replay, offline rule-based model, prompts
demo/              scenario.yaml (with ground truth), brief and vendor docs, the committed store
                   plumbline-demo.rl + its fingerprint, world/ (the docs it resolves to), recordings/;
                   research/ is the battery-research scenario (papers/, errata/, scenario.yaml);
                   software/ is the framework-upgrade scenario (project-docs/, errata/, scenario.yaml)
bench/             scenarios/ (5 changes, hand-labelled), results.md, perf.py
examples/solo-repo the sample repo for the solo demo
skill/             SKILL.md, session-start hook, Claude Code settings example
tests/             unit, propagation (fixed + 500 random graphs vs networkx), MCP, e2e, perf
docs/              manuals and walkthroughs
```

## Hackathon submission

[docs/MANUAL.md](docs/MANUAL.md) has the full manual. [SUBMISSION.md](SUBMISSION.md) contains the
project description, Relate capabilities, third-party tools, AI-assisted development disclosure,
and the judge setup for live Anthropic agents. Live runs need your own `ANTHROPIC_API_KEY`; every
demo works without a key.

## Development

```bash
pip install -e '.[dev]'
pytest -q                                        # ~2 min
PLUMBLINE_RANDOM_EXAMPLES=500 pytest tests/propagation/test_random_graphs.py
python scripts/freeze_demo.py                    # after changing the engine or the scenario
```

CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs the tests on Ubuntu and macOS
(Python 3.11 and 3.12) and a judge run: one install command, `plumbline demo --replay` compared
with [`demo/expected_output.txt`](demo/expected_output.txt), the solo demo, a read-only
inspection of the committed store, and a reproducible `plumbline bench`.

## License

MIT, see [LICENSE](LICENSE). The vendors in the demo (DBX, Graphly, Colstore) are fictional.
