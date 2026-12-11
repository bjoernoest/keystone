# Keystone: hackathon submission

Relate by Neo4j Hackathon. One entry per team: submitted by Bjørn Øst (solo).

## Project title

**Keystone: don't let your agents build on evidence they haven't inspected**
(one project, three layers: the Keystone analytics core, Plumbline and Foreman)

## Tagline

Five citations can be one line of evidence. Keystone counts the lines.

## Description

When agents research, plan and build, they cite sources, and five citations feel like strong support.
Often they are one line of evidence: five pages quoting the same press release, or five docs pages on
one host. Agents act on that as if it were solid, and nothing tells them it isn't.

**Keystone** reads the agent's knowledge graph and counts the *independent* lines of support behind
every claim (node-disjoint paths to distinct roots, from structure alone, not an LLM guess). It finds
the keystone, the single node whose failure removes the most support, and it computes the blast radius
of a change through code and dependencies.

It is wired into two other layers that run on the same Relate graph:

- **Plumbline** hashes the sources (files and URLs) and flags every memory, decision and task that rests
  on something that changed.
- **Keystone** re-scores what survives and files a question when support is weak or gone.
- **Foreman** is the gate. It decides **verify, act, replan or stop**. Weak support sends the agent to
  verify first, and writes are refused until it has.

**Why it is useful.** Agents that coordinate facts (coding agents upgrading a framework, research agents
combining papers, ops agents following runbooks) fail quietly when the ground moves or the evidence
was never as strong as it looked. Keystone makes the weakness visible, blocks the action that depends
on it, and reopens only the work that is actually affected.

**The demo** is a real upgrade, not seeded data. An app written for LangGraph 0.2.76 is migrated to 1.0.0
with the real wheels. An API diff (about 180 changes, 9 used by the app) creates one belief per
affected file. The swap makes them stale, Keystone files questions, the gate says VERIFY, the app's own
tests (deprecations as errors) fail, the code is ported, and the gate reaches ACT. A live dashboard
shows all three layers side by side, linked, with an event feed and human controls (re-verify, approve).
An LLM agent can do the migration itself through the same tools; the gate refuses its writes until it has
verified.

## Demo

- **Video (2 min):** TODO: add the link here before submitting.
- **Run it yourself, no login, no key:** `python demo/live.py --scenario migrate --open`
- **Static dashboard, opens in any browser:** [demo/keystone-dashboard.html](demo/keystone-dashboard.html)
- Walkthrough: [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md)

## Relate capabilities used

Embedded single-file store (`.rl`), no server and no Aura instance. One shared graph: Plumbline writes it,
Keystone reads and scores the same file, and Foreman's in-memory plan links to it by node id (the live demo
keeps it at `.keystone/store.rl`). The store code still lives in the `plumbline/` package, and moving it
into a shared core is the next step. Cypher with multi-type
variable-length paths for ancestry and reachability (Keystone cross-checks these against NetworkX),
`UNWIND` batched writes, unique constraints, explicit transactions, read-only open, and full-text
`SEARCH` for recall. Relate version: `relate-db` 1.5 and 1.6 tested (any `>=1.3,<2`). Learned the hard way: direction
matters for variable-length patterns (0.01 s anchored on the bound node versus 31 s the other way on
10,000 nodes), and Relate caps variable-length patterns at 64 hops, so very deep traversals are done
iteratively. Details in [docs/PLUMBLINE.md](docs/PLUMBLINE.md) and
[keystone-project/README.md](keystone-project/README.md).

## Third-party tools and libraries

Relate (`relate-db`), PyYAML, `mcp` (Plumbline's MCP server), `anthropic` (optional LLM agent),
LangGraph and LangChain (real release wheels downloaded at demo time, never vendored), NetworkX
(cross-check and benchmark), pytest and Hypothesis. The vendors in the toy demos (DBX, Graphly,
Colstore) are fictional.

## AI tools and significant AI use

- **Development:** AI coding assistants (GitHub Copilot CLI and Claude models) wrote most of the code,
  tests and docs under my direction. I chose the design, the scenarios and the acceptance criteria,
  reviewed the output, and ran the tests. I take responsibility for the originality and license
  compliance of the submission.
- **At runtime (optional):** the LLM agent in `demo/llm_agent.py` uses the **Anthropic Messages API**.
  All other demos and features run without any model.
- **Status:** the automated tests use a scripted stand-in for the model (the tool loop, gate and checks are
  real). The agent was also run once against Claude Sonnet on AWS Bedrock with `migrate.py --llm`: it
  ported all four files and the gate ended at ACT. Three more runs without telling the model about the gate also ended at ACT, and each time the gate refused the model's first writes until it had verified. Four runs is not a benchmark, and results vary.

## Setup for judges

Python 3.11 or newer. No server, no account, no key for anything except the optional LLM agent.

```bash
git clone https://github.com/bjoernoest/keystone.git
cd keystone
python -m venv .venv && . .venv/bin/activate
pip install -e . -e keystone-project -e foreman-project
python demo/run_all.py                              # about 10 s, offline
python demo/live.py --scenario migrate --open       # live dashboard (downloads LangGraph wheels once)
```

**Optional, to run the LLM agent:** judges use their own key. Copy `.env.example` to `.env` (git-ignored),
fill in either `ANTHROPIC_API_KEY` or the AWS Bedrock variables (`CLAUDE_CODE_USE_BEDROCK=1`, `AWS_REGION`,
`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`), and optionally `KEYSTONE_MODEL` (default `claude-sonnet-4-5`;
on Bedrock a model or inference-profile id). Then:

```bash
python demo/live.py --scenario migrate --open   # press "Run the LLM agent"
```

No API keys are committed to the repository.

## Prior work

Everything in this repository was written during the Contest Period (2026-11-30 to 2026-12-11). No
earlier code of mine is reused. Open-source libraries are listed above.

## Repository

https://github.com/bjoernoest/keystone (public, topics `relate` and `relate-neo4j-hackathon`)
