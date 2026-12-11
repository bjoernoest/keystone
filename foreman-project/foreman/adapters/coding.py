"""Turn a small coding task into a plan graph.

This adapter is intentionally explicit: the task author supplies the goal and
plan, and the adapter discovers checks from the repository's tests. It does not
pretend to infer arbitrary plans or assumptions.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from ..graph import PlanGraph


def build_task(repo: Path, goal: str, actions: list[dict], assumptions: list[dict],
               checks: list[dict]) -> PlanGraph:
    """Build a plan graph from a simple task manifest.

    ``actions``: [{id, text, cost?, depends_on?, implements?, requires?}]
    ``assumptions``: [{id, text, uncertainty?, load_bearing?, status?}]
    ``checks``: [{id, text, cost?, resolves?}]
    """
    g = PlanGraph()
    g.add_goal("goal", goal)
    for a in assumptions:
        g.add_assumption(a["id"], a["text"], load_bearing=a.get("load_bearing", True),
                         uncertainty=a.get("uncertainty", 0.5), cost=a.get("cost", 1.0),
                         status=a.get("status", "untested"))
    for c in checks:
        g.add_check(c["id"], c["text"], cost=c.get("cost", 1.0), resolves=c.get("resolves", []))
    for a in actions:
        g.add_action(a["id"], a["text"], cost=a.get("cost", 1.0), status=a.get("status", "pending"))
        g.implements(a["id"], a.get("implements", "goal"))
        for dep in a.get("depends_on", []):
            g.depends_on(a["id"], dep)
        for assumption in a.get("requires", []):
            g.requires(a["id"], assumption)
    return g


def run_pytest(repo: Path, timeout: int = 120) -> tuple[bool, str]:
    """Run a repository's tests; used as an evidence-producing check."""
    p = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=repo, capture_output=True,
                       text=True, timeout=timeout)
    return p.returncode == 0, (p.stdout + p.stderr).strip()


def run_check(graph: PlanGraph, check_id: str, repo: Path) -> dict:
    """Run pytest and record the result as a check verdict."""
    from ..engine import PlanGovernor
    ok, output = run_pytest(repo)
    gov = PlanGovernor(graph)
    verdict = gov.record_check(check_id, ok, output[-1000:])
    return {"passed": ok, "verdict": verdict, "output": output[-1000:]}
