# Foreman

**Agents should not act on unchecked assumptions. A gate should decide: verify, act, replan, or stop.**

Foreman is a graph-native plan governor for agents. It does not invent plans and it does not
replace LangGraph, MCP, or a formal planner. It models what a plan rests on and decides whether the
agent may act.

- A **Goal** is what should be achieved.
- **Actions** implement the goal and depend on other actions.
- **Assumptions** are what the actions rely on.
- **Checks** are executable or observable tests of assumptions.
- **Evidence** supports or refutes assumptions.

The graph computes coverage, risk, blocked work, and the next action. The agent executes; the graph
steers.

## Quick start

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
foreman demo
pytest -q
```

## What it does

Given a plan, Foreman routes the agent to one of five states:

| Route | Meaning |
|---|---|
| `act` | At least one action is ready; all its assumptions are validated. |
| `verify` | A check can resolve a load-bearing untested assumption before more work. |
| `replan` | A refuted assumption blocks actions or the goal. |
| `stop` | Actions wait on incomplete dependencies or no path remains. |
| `done` | All actions are complete. |

Checks are ranked by leverage:

```text
leverage = uncertainty × downstream action cost × downstream action count / check cost
```

That means the agent tests the assumption that would invalidate the most work per unit of
verification cost, not the first item in a list.

## Example

A coding agent plans a payment-client migration:

```text
Goal: Migrate payment service to client v3

Actions:
  design      requires all_calls_resolved
  implement   requires idempotency + all_calls_resolved, depends_on design
  tests       requires retry_semantics, depends_on implement
  docs        depends_on tests

Assumptions:
  idempotency: v3 accepts the existing idempotency-key format (untested, uncertainty 0.85)
  retry_semantics: retry/timeout behavior is unchanged (validated)
  all_calls_resolved: dynamic call sites are resolved (untested, uncertainty 0.7)
```

Foreman routes to `verify` with the idempotency contract check. If it fails, the graph marks the
assumption refuted, blocks `implement`, `tests`, and `docs`, and routes to `replan` before any
implementation work is done.

Run the full gate-vs-no-gate demo:

```bash
foreman demo
```

The no-gate path executes all four actions and then fails at integration. The gated path verifies
one assumption, prevents three wasted actions, and re-plans around the failed assumption.

## Python API

```python
from foreman import PlanGraph, PlanGovernor

g = PlanGraph()
g.add_goal("goal", "Migrate the payment service")
g.add_assumption("idempotency", "v3 accepts the existing key format",
                 load_bearing=True, uncertainty=0.85)
g.add_action("implement", "Implement the v3 adapter", cost=3)
g.requires("implement", "idempotency")
g.implements("implement", "goal")
g.add_check("contract", "Run the idempotency contract test", cost=1,
            resolves=["idempotency"])

gov = PlanGovernor(g)
decision = gov.decide("goal")
assert decision.route == "verify"
assert decision.check == "contract"

gov.record_check("contract", False, "v3 rejects legacy keys")
assert gov.decide("goal").route == "replan"
```

## LangGraph

```python
from foreman.gate import make_langgraph_gate, make_langgraph_router

gate = make_langgraph_gate(governor, goal="goal")
router = make_langgraph_router(governor, {
    "act": "execute", "verify": "verify", "replan": "plan", "stop": "end", "done": "end",
})
graph.add_node("gate", gate)
graph.add_conditional_edges("gate", router)
```

The gate is deterministic. The LLM proposes the plan and interprets the route; it does not decide
whether the plan is safe.

## What Relate does

Relate is the persistent plan graph. It stores goals, assumptions, actions, checks, evidence and
relations, and it provides the Cypher queries for dependency closure, blocked work, and evidence.
The engine uses graph traversal to compute which actions a refuted assumption invalidates and which
checks unlock the most downstream work. One `.rl` file is a complete, inspectable plan.

## Honest limits

- Foreman cannot know whether the assumptions are complete. It only makes the declared assumptions
  and their validation state explicit.
- Leverage and risk are heuristics, not probabilities.
- It does not replace a planner, a theorem prover, or a test suite.
- Dynamic behavior still needs runtime checks. A static plan graph does not prove code correct.
- It is most useful for long-horizon tasks with load-bearing assumptions and cheap verification.
  It is overkill for single-step tool calls.

## Tests

```bash
pytest -q
```

12 tests cover the routing semantics, blocking, re-planning, gate behavior, LangGraph adapter, and
the deterministic demo.

## License

MIT. Relate is Apache-2.0.
