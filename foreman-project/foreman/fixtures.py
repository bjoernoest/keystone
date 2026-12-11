"""Hand-built plans with known governance outcomes."""
from .graph import PlanGraph


def payment_migration() -> PlanGraph:
    """A coding agent migrates a payment client to library v3.

    The plan has three load-bearing assumptions. The idempotency assumption is
    untested, high-uncertainty, and blocks the implementation and tests. The
    retry assumption is validated. The dynamic-call assumption is unresolved.
    """
    g = PlanGraph()
    g.add_goal("goal", "Migrate payment service to client library v3")
    g.add_assumption("a:idempotency", "v3 preserves idempotency-key semantics",
                     load_bearing=True, uncertainty=0.85, cost=1.0)
    g.add_assumption("a:retry", "v3 retry and timeout semantics are unchanged",
                     load_bearing=True, uncertainty=0.4, cost=1.0, status="valid")
    g.add_assumption("a:calls", "all dynamic call sites are resolved",
                     load_bearing=True, uncertainty=0.7, cost=1.0)
    g.add_action("a:design", "Design the migration adapter", cost=1.0)
    g.add_action("a:implement", "Implement the v3 client adapter", cost=3.0)
    g.add_action("a:tests", "Write and run migration tests", cost=2.0)
    g.add_action("a:docs", "Update integration docs", cost=1.0)
    g.add_check("c:idempotency", "Run the idempotency contract test", cost=1.0,
                resolves=["a:idempotency"])
    g.add_check("c:calls", "Trace runtime calls on the sandbox", cost=2.0,
                resolves=["a:calls"])
    g.requires("a:design", "a:calls")
    g.requires("a:implement", "a:idempotency")
    g.requires("a:tests", "a:idempotency")
    g.requires("a:tests", "a:retry")
    g.depends_on("a:implement", "a:design")
    g.depends_on("a:tests", "a:implement")
    g.depends_on("a:docs", "a:tests")
    for action in ("a:design", "a:implement", "a:tests", "a:docs"):
        g.implements(action, "goal")
    g.blocks("a:idempotency", "goal")
    return g
