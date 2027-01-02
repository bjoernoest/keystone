<p align="center">
  <img src="docs/images/keystone-pixel.gif" alt="Pixel art: five citations hold up a bridge's keystone, a robot finds they are one source, verifies with two independent ones, and crosses" width="860">
</p>

# Keystone

*Don't build on a keystone you haven't inspected.*

**Keystone tells an AI agent when the evidence behind a claim is thinner than it looks.**

Five citations can be one line of evidence: five sites carrying the same press release, or five docs
pages from one vendor. Keystone counts the *independent* lines of support from graph structure (node-disjoint
paths to distinct roots, no LLM involved), finds the single node whose failure removes the most support,
and computes the blast radius of a change through code and dependencies.

<img src="docs/images/header.svg" alt="Keystone: five citations whose paths all end at one source, counted as one independent line of support" width="860">


```text
Graphly handles our 6-hop supplier queries      3 citations -> 1 independent line   (echo)
The team can run Kubernetes                     1 citation  -> 1 independent line   (thin)
```

Built on [Relate by Neo4j](https://relatedb.ai) (embedded graph database, no server) for the
Relate by Neo4j Hackathon. It is useful for any agents that must coordinate facts and then act on them:
coding agents, research agents, ops agents.

## Three layers (this repo)

| Layer | Question it answers | Folder |
|---|---|---|
| **Keystone** (the analytics core) | Is the evidence really independent? How much rests on this node? | [keystone-project/](keystone-project/) |
| **Plumbline** | Has the ground moved? Which memories and tasks rest on a changed source? | [plumbline/](plumbline/), [reference](docs/PLUMBLINE.md) |
| **Foreman** | Should the agent proceed? Gate: verify, act, replan or stop | [foreman-project/](foreman-project/) |

Plumbline hashes sources and flags what rests on a change. Keystone re-scores the support that is left
and files a question when it is weak. Foreman reads that and decides. Weak support sends the agent to
*verify* instead of *act*, and the gate blocks writes until it has.

## Setup

Python 3.11 or newer (tested on 3.11 and 3.13). Relate is `relate-db` 1.5 and 1.6 tested (any `>=1.3,<2`). No server, no account.

```bash
git clone https://github.com/bjoernoest/keystone.git
cd keystone
python -m venv .venv && . .venv/bin/activate
pip install -e . -e keystone-project -e foreman-project
```

PyPI names of the layers: `keystone-graph`, `plumbline-graph`, `foreman-graph`
(imports `keystone`, `plumbline`, `foreman`). The three are installed from this repo.

Optional, for research groups: [paper-project/](paper-project/) reads a paper draft with your own model and shows what
each claim rests on. It uses the analytics core and changes nothing in it: `pip install -e keystone-project -e paper-project`.

## Try it (no API key needed)

**1. The gate changes its mind (about 10 s).**

```bash
python demo/run_all.py
```

A vendor review is built, scored and gated. Without Keystone the gate says `ACT`; with it, `VERIFY`.
Then a source file changes: Plumbline flags it, Keystone shows the surviving support dropped, Foreman
moves to `REPLAN`.

**2. The live dashboard (the main demo).**

```bash
python demo/live.py --scenario migrate --open        # a legacy app, LangGraph 0.2.76 -> 1.0
python demo/live.py --open                            # an app on LangGraph 0.6 -> 1.0
```

Opens `http://127.0.0.1:8765`: Plumbline's memory graph, Keystone's independence scores and blast radius,
and Foreman's plan and gate, linked (click a belief in any panel to follow it). Press **Run the agent** to
watch a scripted agent obey the gate: the upgrade makes beliefs stale, Keystone files questions, the gate
says VERIFY, the app's own tests run as checks and fail, the code is ported, the checks pass and the gate
reaches ACT. **Re-verify** and **Approve anyway** let a human steer. The same actions are available over
HTTP (`POST /api/action`).

The first run downloads the real LangGraph wheels (`pip download --no-deps`) into a local cache, so it
needs network access once.

**3. A static copy** of the same dashboard needs nothing: open
[demo/keystone-dashboard.html](demo/keystone-dashboard.html). `docs/keystone-demo.html` is a short
visual walkthrough, and `keystone-project/examples/keystone-viewer.html` shows the Keystone scenes.

**4. CLI versions of the real upgrades.**

```bash
python demo/langgraph_upgrade/run.py       # real LangGraph 0.6.11 -> 1.0.0
python demo/langgraph_upgrade/migrate.py   # legacy 0.2.76 app -> 1.0.0, found from the API diff
```

[apidiff.py](demo/langgraph_upgrade/apidiff.py) parses both wheels with `ast` (nothing imported) and lists
removed, moved and newly deprecated symbols and changed parameters: about 180 changes from 0.2.76, 9 of
them used by the app. Known gap: a parameter removed from a function that accepts `**kwargs` is not seen
by the diff; the app's tests catch it.

## Real LLM agent (needs your own key)

Press **Run the LLM agent** in the live dashboard (the **no hints** button does not tell the model about the gate, so you can watch it refuse the first edits), or run
`python demo/langgraph_upgrade/migrate.py --llm` (add `--no-hints` to see the gate refuse the first writes). A model does the migration through file tools,
`search` over the library source, `run_tests` and three Keystone tools (`gate`, `beliefs`, `run_check`).
`write_file` is refused while Foreman says VERIFY, so the gate steers the model.

- **Provider:** Anthropic Messages API (`anthropic` Python client), or AWS Bedrock.
- **Keys:** `cp .env.example .env` and fill in one option. `.env` is git-ignored and is read by
  `demo/llm_agent.py` (values in it override your shell). Plain environment variables work too. Nothing
  is stored in the repo.
  - Anthropic API: `ANTHROPIC_API_KEY`.
  - Bedrock: `CLAUDE_CODE_USE_BEDROCK=1`, `AWS_REGION`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`
    (optionally `AWS_SESSION_TOKEN`, or a custom `ANTHROPIC_BEDROCK_BASE_URL`).
- **Model:** `KEYSTONE_MODEL`, default `claude-sonnet-4-5`. On Bedrock use a model or inference-profile id,
  e.g. `eu.anthropic.claude-sonnet-4-5-20250929-v1:0`.

Everything else, including all the demos above, works without a key.

## Why Relate

The three layers work on one shared graph in a Relate single-file store. Plumbline writes the memories,
sources and assumptions into it, Keystone reads the same file and scores it, and Foreman's plan graph is
built in memory and linked to the same records by node id. `demo/live.py` keeps this file at
`.keystone/store.rl` (change it with `--store`; it is rebuilt on reset and git-ignored). Known limit: the
store code still lives in `plumbline/` and each package carries a copy of it. One shared core package is
the next step. Keystone and Plumbline use Cypher for ancestry and reachability queries (multi-type variable-length paths anchored on
the bound node, `UNWIND` batches, unique constraints, explicit transactions, read-only open,
full-text `SEARCH` for recall). The committed [demo/plumbline-demo.rl](demo/plumbline-demo.rl) is a whole
team memory in one file. Details and measurements: [docs/PLUMBLINE.md](docs/PLUMBLINE.md) and
[keystone-project/README.md](keystone-project/README.md).

One writer per `.rl` file: when `live.py` or `plumbline serve-mcp` is running, it owns the store.

## Tests

```bash
pip install -e '.[dev]'
pytest -q        # about 2 minutes; the LangGraph demo tests skip without network
```

## Prior work and disclosures

- **Contest Period:** everything here was written between 2026-11-30 and 2026-12-11. There is no earlier
  code, and nothing was imported from another project of mine.
- **AI tools:** AI coding assistants (Claude models) wrote most of the code and
  docs under my direction: I set the design and the demo scenarios, reviewed the output and run the
  tests. The tests use a scripted stand-in for the model. The real-LLM path in `demo/llm_agent.py`
  was also run once against Claude Sonnet on AWS Bedrock (`migrate.py --llm`): the model ported all four files
  and the gate ended at ACT.
- **Third-party:** Relate (`relate-db`), PyYAML, `mcp`, `anthropic`, LangGraph and LangChain (real wheels
  are downloaded for the demo and are never vendored), NetworkX (cross-check and benchmark),
  pytest and Hypothesis.
- The vendors in the toy demos (DBX, Graphly, Colstore) are fictional.

## Layout

```text
keystone-project/   Keystone: analytics, gate, viewer, tests
foreman-project/    Foreman: plan graph and verify/act/replan/stop gate
plumbline/          Plumbline: stale-aware memory, CLI, MCP server
demo/               run_all.py, live.py (dashboard server), llm_agent.py, langgraph_upgrade/,
                    legacy_app/ and legacy_solution/ (the migration demo)
docs/               WALKTHROUGH.md, PLUMBLINE.md, MANUAL.md, VSCODE.md
tests/              unit, propagation, MCP, e2e, demo tests
```

MIT, see [LICENSE](LICENSE).
