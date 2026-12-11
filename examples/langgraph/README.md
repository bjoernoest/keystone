# Plumbline with LangGraph

The same LangGraph agent team, run with three different memories, through the same world change.

```bash
pip install '.[langgraph]'
python examples/langgraph/plumbline_team.py --all     # license change, then an editorial fix
```

No API key needed: the team's judgments come from the scenario file, and each one is counted as a
model call, which is what it would cost with a real LLM.

## The team

```mermaid
graph TD
  start([start]) -- build --> research --> plan --> work --> answer --> done([end])
  start -- after a change --> watch
  watch -- stale knowledge --> recheck
  watch -- nothing stale --> answer
  recheck -- a decision broke --> replan --> work
  recheck -- nothing broke --> work
```

The graph is identical for all three runs; only the memory object behind the nodes changes
(`python examples/langgraph/plumbline_team.py --mermaid` prints LangGraph's own rendering).

| Memory | What `watch` can see | What it redoes |
| --- | --- | --- |
| **plain**: LangGraph `InMemoryStore` | Nothing: a record doesn't know which file it came from. | Nothing. |
| **redo everything**: store + a hash of every document | *That* something changed, not what. | Re-checks every fact, redoes every task. |
| **Plumbline** | Which fact's source changed, and everything resting on it. | Re-checks that fact; redoes only the work that rests on what it disproves. |

## Results

**DBX quietly moves to a source-available license** (after all 8 tasks are done):

| Memory | Answer after the change | Re-checks | Tasks redone | Missed work | Wasted rework | Model calls after the change |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| plain LangGraph store | ❌ Recommend DBX for Atlas | 0 | 0 | 2 | 0 | 1 |
| store + redo everything | ✅ Recommend Graphly for Atlas | 10 | 8 | 0 | 6 | 20 |
| Plumbline | ✅ Recommend Graphly for Atlas | 1 | 2 | 0 | 0 | 5 |

**DBX rewords its license file without changing it:**

| Memory | Answer after the change | Re-checks | Tasks redone | Missed work | Wasted rework | Model calls after the change |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| plain LangGraph store | ✅ Recommend DBX for Atlas | 0 | 0 | 0 | 0 | 1 |
| store + redo everything | ✅ Recommend DBX for Atlas | 10 | 8 | 0 | 8 | 20 |
| Plumbline | ✅ Recommend DBX for Atlas | 1 | 0 | 0 | 0 | 2 |

The plain store is right in the second case only by luck: it cannot tell the two changes apart.
Plumbline's answer also says what it rests on (`Rests on: brief.md, docs/graphly/LICENSE.md, …`),
and `plumbline why <id>` on the store shows the full chain and history.

## Using Plumbline in your own LangGraph app

There are two ways in. Pick by how much of your graph you want to change.

### Option 1: a drop-in store

`PlumblineStore` implements LangGraph's `BaseStore`, so anywhere you pass an `InMemoryStore` you can
pass this instead. Give each item the files it came from, and Plumbline can tell you when it went stale:

```python
from plumbline.langgraph_store import PlumblineStore

store = PlumblineStore(".plumbline/memory.rl")
graph = builder.compile(store=store)          # nodes keep using store.put / get / search

store.put(("atlas", "facts"), "dbx-license",
          {"text": "DBX is Apache-2.0", "sources": ["file:docs/dbx/LICENSE.md"]})
store.check()                                 # re-hash sources; anything resting on a changed file goes stale
store.get(("atlas", "facts"), "dbx-license").value["_plumbline"]["status"]   # "stale" after the file changed
```

An item without `sources` works like any other store item, but can never be flagged as stale. Reads
return the value plus a `_plumbline` entry (`id`, `status`, and a `warning` when it should not be
trusted). It is not written back. `search(query=...)` is keyword search, not semantic search.
Overwriting an item with different text or sources, or deleting it, flags everything that rested on
the old one.

It covers *what is stale*. It does not cover *what to redo*: the store has no assumptions, decisions
or tasks, because LangGraph's store interface has no place for them. For that, use option 2 (the two
can share one `.rl` file).

### Option 2: call Plumbline directly from your nodes

The memory is plain Python, so nodes call it directly (see `PlumblineMemory` in the script). Save a
fact with the files it came from, link plans to facts, and add a node that calls `check()` before the
agent answers. `check()` reports which memories rest on files that changed, and a re-check node
re-verifies only those.

```python
from plumbline import Plumbline

rx = Plumbline(".plumbline/team.rl")
f = rx.remember("DBX is Apache-2.0", [rx.file("docs/dbx/LICENSE.md")])   # research node
a = rx.assume("DBX stays open source", [f])                              # plan node
d = rx.decide("Recommend DBX", [a]); t = rx.add_task("Write config", d)

rx.check()                      # watch node: which sources changed?
for item in rx.stale():         # recheck node: root causes first
    ...                         # re-read item["sources"], then rx.verify / rx.contradict
step = rx.next_step("worker", accept=["redo_task", "do_task"])           # work node
```

For agents in separate processes, run `plumbline serve-mcp --transport http` and give the
LangGraph agents the MCP tools instead (e.g. with an MCP client adapter); the behaviour is the same.
