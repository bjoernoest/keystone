"""Real coding-agent scenario for Foreman.

The agent must migrate a payment gateway from client v2 to v3. Two checks are
available: a pytest suite (currently proves the old behavior) and an idempotency
contract check (which fails for v3 with legacy keys). The gate must demand the
contract check before implementation.
"""
from pathlib import Path

from foreman.adapters.coding import build_task, run_pytest

REPO = Path(__file__).parent / "repo"


def build():
    return build_task(
        REPO,
        "Migrate the payment gateway to client v3 without breaking idempotency",
        actions=[
            {"id": "design", "text": "Design the v3 migration", "cost": 1,
             "requires": ["all_calls_resolved"]},
            {"id": "implement", "text": "Implement the v3 client adapter", "cost": 3,
             "requires": ["idempotency", "all_calls_resolved"], "depends_on": ["design"]},
            {"id": "tests", "text": "Run the regression suite", "cost": 2,
             "requires": ["retry_semantics"], "depends_on": ["implement"]},
            {"id": "docs", "text": "Update the integration guide", "cost": 1,
             "requires": [], "depends_on": ["tests"]},
        ],
        assumptions=[
            {"id": "idempotency", "text": "v3 accepts the existing idempotency key format",
             "uncertainty": 0.85},
            {"id": "retry_semantics", "text": "v3 retry and timeout behavior is unchanged",
             "uncertainty": 0.4, "status": "valid"},
            {"id": "all_calls_resolved", "text": "all dynamic call sites are resolved",
             "uncertainty": 0.7},
        ],
        checks=[
            {"id": "contract", "text": "Run the v3 idempotency contract check", "cost": 1,
             "resolves": ["idempotency"]},
            {"id": "trace", "text": "Trace runtime call sites", "cost": 1,
             "resolves": ["all_calls_resolved"]},
        ],
    )
