# Keystone

**Agents shouldn't just retrieve evidence. They should know how much of it is independent, and what it all rests on.**

Keystone is a structural evidence analytics layer built on Relate by Neo4j. It answers questions
that text retrieval and lockfiles cannot:

- **Independent support:** five citations may be one line of evidence. Keystone counts node-disjoint
  support paths to distinct roots.
- **Keystones:** which single method, dataset, package or function would, if wrong, remove the most
  independent support?
- **Blast radius:** given a changed package or function, which entry points and tests can actually
  reach it, with a witness path and rerun order?

```text
7 papers support the claim, but 5 reuse dataset H.   A citation counter says 7; the graph says 3.
```

Keystone is one part of a loop: Plumbline detects a changed source, Keystone scores what support is
left, and Foreman gates the agent. Run `python demo/run_all.py` from the repo root.

Every number comes from graph structure. The LLM may explain it, but never produces it.

## Quick start

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
keystone demo
keystone view -o keystone-viewer.html   # offline interactive strands/collapse/blast radius
keystone validate --synthetic           # Relate vs Python traversal cross-check
pytest -q
```

## Example data

`keystone seed` fills a store with a populated example: *do neonicotinoids drive wild-bee decline?*
(3 claims, 11 papers, 6 datasets, 2 methods) plus the Python pipeline that analyses it
(packages, functions, entry points, tests, one unresolved dynamic call).

```bash
keystone --store bees.rl seed
keystone --store bees.rl independent C1     # 5 papers, 3 independent lines
keystone --store bees.rl keystones --target-kind Claim
keystone --store bees.rl blast pkg:statsmodels   # must vs may targets, rerun order, unresolved calls
keystone view -o keystone-viewer.html       # scenes 4 and 5 show the example
```

For blast radius on its own, `keystone --store orders.rl seed --example blast` builds an orders
service (8 packages, 13 functions, 5 entry points, 7 tests). Changing `httpcore` must rerun
`test_create_order`, may affect `test_send_email` (static path only, plus an unresolved dynamic
call), and does not reach `test_parse_date`. Scene 6 of the viewer lets you pick any package.

## Real inputs

**Plumbline memory.** Keystone reads a Plumbline `.rl` file read-only and scores each belief by how many
*independent* source lines support it. Sources count once when they share a declared origin, a DOI, arXiv id
or repository owner, a publisher's domain, or largely the same text. Pages whose origin cannot be determined
(forum posts, shared documents) count as one line together. Declare an origin with
`plumbline remember ... --url <page> --origin <DOI, URL or name>`. Limit: reports of one event in different
words are not recognised as one origin unless you declare it.

```bash
keystone ingest-plumbline demo/plumbline-demo.rl --surviving   # graph of evidence that is still valid
keystone weak demo/plumbline-demo.rl                           # beliefs with < 2 independent lines
keystone weak demo/plumbline-demo.rl --push --block            # file a Plumbline question per weak belief,
                                                               # and block tasks that rest on it
```

Severities: `unsupported`, `eroded` (lost lines after a source changed), `echo` (many citations, one line),
`thin`. Pushing is idempotent. Viewer scene 7 shows the before/after.

**A real repo.** `keystone ingest-repo PATH` builds a static call graph (modules, functions, tests, entry
points, dynamic-call "unknown" nodes) plus pip packages and their transitive requirements.
Then `keystone blast pkg:<name>` shows what a package change can reach. All edges are static, so results are
`may` targets, never `must`.

## Reuse functions instead of writing them again

These commands read Python, JavaScript and TypeScript projects directly. They need no store and never run your
project's code. JavaScript and TypeScript need Node and TypeScript 5 or 6, in the project or
installed globally. TypeScript 7 has no compiler API to call; add version 6 next to it with
`npm install --save-dev @typescript/typescript6`. Python alone needs none of this.

```bash
keystone find "round an invoice total"    # is there already a function for this?
keystone callers billing.round_total      # who uses it, including uses that could not be settled
keystone duplicates                       # functions with the same or nearly the same body
```

The index is brought up to date on every call; `.keystone/` only holds a cache. With the `PostToolUse` hook in
[`skill/claude-settings.example.json`](../skill/claude-settings.example.json), Claude Code also tells the agent when a function it just added is
identical to an existing one, very similar, or named almost the same. It warns and never blocks, because similar code can be intended.

Calls are followed through imports, `self`, base classes, and variables whose class follows from an assignment or a type
annotation. For JavaScript and TypeScript the compiler's
type checker does this. Any other method call is listed as a *possible* use of every function with that name, so types make the
result sharper. In `ingest-repo` graphs those are `MAY_CALL` edges: outside the blast radius, but reported next to it.

Limits: Python, JavaScript and TypeScript only, without `.vue` and `.svelte` files; minified and very large files are skipped, and
`ingest-repo` graphs hold Python only. `find` compares words, not meaning. Copies are recognised by their code, so two different ways to do the same
thing are missed unless their names are alike. Uses through `getattr`, configuration files or other repositories are not seen.

## Uncertainty is explicit

Every edge is either **observed** at runtime or **statically inferred**. Blast radius has two modes:

- `mode="must"`: only runtime-observed paths. These are the must-affected targets.
- `mode="may"` (default): resolved static and observed paths. These are potentially affected.

The result separates `must_targets`, `may_targets`, and `unresolved_dynamic`. A dynamic call that
cannot be resolved is reported; it is never silently treated as safe.

```python
br = blast_radius(graph, "pkg:httpcore", target_kinds=("EntryPoint", "Test"), mode="must")
print(br.must_targets)   # only paths that actually ran
print(br.may_targets)    # static-only paths, if mode="may"
```

A Python runtime tracer (`keystone.runtime.trace_calls`) records observed CALLS edges. Static edges
are still useful, but they never produce a "proven safe" claim. Calls that cannot be resolved statically
become explicit `Unknown` nodes with `UNKNOWN_CALL` edges; when the caller is reachable they appear
under `unresolved_dynamic` in the result.

## Policies and sensitivity

Independence depends on what counts as a root. Named presets make the assumptions explicit:

```python
from keystone.policies import preset, sensitivity_range

strict = preset("science-strict")         # shared methods collapse independence
replication = preset("science-replication")  # only shared data collapses independence
r = sensitivity_range(graph, "C", [strict, replication])
print(r["min"], r["max"])                 # report a range, not false precision
```

Presets: `science-strict`, `science-replication`, `software-package`, `software-runtime`,
`agent-trace`. You can also construct a `Policy` directly.

Every independence result carries `policy` provenance: preset name/version, edge types, root kinds,
observed/confidence thresholds, terminal-root setting, and the disclaimer
`structural metric under the declared policy; not truth`.

## Performance and scale

The graph loads a versioned adjacency index once per mutation, and analysis results are cached by
graph fingerprint + policy. A 2,000-node chain blast radius is ~0.04 s (cached ~0.003 s). Independence
is max-flow; it is capped by `Policy.max_nodes` (default 5000) and reports when a subgraph is too
large rather than silently computing for minutes.

## Adapter contract

Adapters emit the same generic graph. `keystone.adapters.base` defines the manifest and conformance
checks: stable ids, declared node/edge types, evidence on every edge, observed/static flags, and
explicit limitations. Run `validate_graph(graph, manifest)` to verify an adapter.

## The three analyses

```python
from keystone import EvidenceGraph, Policy, independent_support, keystones, blast_radius
from keystone.fixtures import science_echo, software_blast, keystone_fixture

# Echo chamber: 7 supports, 3 independent roots
g = science_echo()
ind = independent_support(g, "C2", Policy(
    root_kinds=("Dataset",),
    support_edges=("SUPPORTED_BY",),
    ancestry_edges=("DERIVES_FROM",),
))
assert ind.citation_count == 7
assert ind.lines == 3

# Keystone: removing method M costs three claims their support
kg = keystone_fixture()
ranked = keystones(kg, targets=["C1", "C2", "C3"],
                   policy=Policy(root_kinds=("Paper",),
                                 support_edges=("SUPPORTED_BY", "USES"),
                                 ancestry_edges=("DERIVES_FROM",)))
assert ranked[0].node == "M"

# Blast radius: httpcore reaches one test, not the whole dependency tree
sg = software_blast()
br = blast_radius(sg, "pkg:httpcore", target_kinds=("EntryPoint", "Test"))
assert br.targets == ["fn:invoice_sync", "test:invoice"]
```

## Graph model

The core is generic. Adapters decide what the nodes mean.

| Node examples | Edge examples |
|---|---|
| Claim, Paper, Dataset, Method, Function, PackageVersion, EntryPoint, Test, Run, Source | `SUPPORTED_BY`, `DERIVES_FROM`, `USES`, `CALLS`, `DEPENDS_ON`, `CONTRADICTS`, `TESTS` |

A `Policy` defines which edges carry support, which merge ancestry, and which kinds are independent
roots. The same engine therefore handles:

- Science: five papers that share one dataset.
- Software: ten services that share one transitive package or internal helper.
- Agent runs: five sources that all originate from one tool call.

## How the numbers are computed

- **Relate** stores the graph and performs the Cypher ancestry/reachability traversals. The
  `native_downstream()` frontier query is cross-checked against the Python adjacency traversal
  in tests. Relate caps variable-length patterns at 64 hops, so deep traversals use Cypher
  frontiers, one indexed query per depth.
- **NetworkX** computes node-disjoint max-flow for independence and simulates node removal for
  keystones. This is the honest division: every number comes from graph structure, not an LLM.
- `blast_radius` returns witness paths and a topological rerun order, not just a count.
- Results are labeled by confidence: static edges, runtime-observed edges, and possible dynamic gaps.

## The verification gate

`keystone.gate` is the agentic part: an observer records tool outputs and claims, and a gate in the
agent's control flow returns `ok`, `weak`, `echo`, `contested`, or `unverified`. The agent can ignore
a tool; it cannot ignore a gate in its graph.

```python
from keystone.gate import gate

verdict = gate(graph, {"claim:shift": "Warming shifts ranges upward"})
if verdict["route"] == "research":
    print(verdict["reason"])   # 5 supports collapse to one independent root
```

A LangGraph node adapter is available as `keystone.gate.make_langgraph_gate`.

## What this is not

- It is not truth detection. Independence is a policy-defined structural metric.
- It does not prove code safe. Static and observed edges are incomplete; dynamic calls are unknown.
- It is not a general semantic parser for arbitrary repositories. The software adapter handles one
  Python shape; other adapters emit the same graph model.

## Viewer

`keystone view` writes a self-contained HTML page (no server, no CDN) with three scenes:
the echo chamber, the keystone collapse, and the software blast-radius path. Every number is
computed from the graph; the page is a deterministic artifact.

## Corpus

`corpus/` contains a real Python package whose `httpcore` path reaches one test, plus a disclosed
synthetic science corpus with expected counts. The science papers are fictional; the structure is
the test subject. Tests verify both corpora end to end.

## Submission

[SUBMISSION.md](../SUBMISSION.md) contains the project description, Relate capabilities, the
Relate/NetworkX division, uncertainty model, AI-assisted development disclosure, and judge setup.

## Tests

```bash
pytest -q
```

41 tests cover the hand-built traps, random graphs, semantic fixtures, runtime tracing,
adapter conformance, viewer data, and both corpora.

The suite includes hand-built traps with known answers, 50 random graphs checked against independent
NetworkX references, semantic fixtures for independence policy, runtime tracing, adapter
conformance, a software-adapter test, corpus tests, viewer data, and gate tests.

## License

MIT. Relate is Apache-2.0.
