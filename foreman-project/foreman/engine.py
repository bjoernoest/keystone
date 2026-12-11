"""Plan governance: coverage, risk, and next-action routing.

The engine is deterministic. An LLM may propose the plan and read the verdict,
but the graph decides whether the plan is safe to act on.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .graph import PlanGraph, id_key

ROUTE_ORDER = ("stop", "replan", "verify", "act", "done")


@dataclass
class Policy:
    """How strict the gate is.

    ``verify_untested``: if False, untested assumptions do not block actions.
    ``min_uncertainty``: assumptions below this are treated as background noise.
    ``max_check_cost``: do not recommend a check more expensive than this.
    """

    verify_untested: bool = True
    min_uncertainty: float = 0.0
    max_check_cost: float = float("inf")
    require_load_bearing_only: bool = True


@dataclass
class Decision:
    route: str
    reason: str
    goal: str | None = None
    assumption: str | None = None
    check: str | None = None
    action: str | None = None
    blocked_actions: list[str] = field(default_factory=list)
    runnable_actions: list[str] = field(default_factory=list)
    next_actions: list[str] = field(default_factory=list)
    coverage: float = 0.0
    risk: float = 0.0
    details: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return self.__dict__.copy()

    @property
    def passes(self) -> bool:
        return self.route in ("act", "done")


class PlanGovernor:
    def __init__(self, graph: PlanGraph, policy: Policy | None = None):
        self.g = graph
        self.policy = policy or Policy()

    # ------------------------------------------------------------------ state
    def assumption_status(self, assumption_id: str) -> str:
        node = self.g.get(assumption_id)
        if node.get("status") in ("valid", "refuted", "superseded"):
            return node["status"]
        evidence = self.g.evidence_for(assumption_id)
        if any(e["rel"] == "REFUTES" for e in evidence):
            return "refuted"
        if any(e["rel"] == "SUPPORTS" for e in evidence):
            return "valid"
        return "untested"

    def _required_assumptions(self, action_id: str) -> set[str]:
        out = set()
        for a in self.g.assumptions_of(action_id):
            node = self.g.get(a)
            if self.policy.require_load_bearing_only and not node.get("load_bearing", True):
                continue
            if node.get("uncertainty", 0.5) < self.policy.min_uncertainty:
                continue
            out.add(a)
        return out

    def _action_deps(self, action_id: str) -> set[str]:
        """Direct action dependencies (not the transitive closure)."""
        return {e["dst"] for e in self.g.edges("REQUIRES")
                if e["src"] == action_id and self.g.get(e["dst"])["kind"] == "Action"}

    def _downstream_actions(self, action_id: str) -> set[str]:
        return {n for n in self.g.downstream(action_id, ("REQUIRES",))
                if self.g.get(n)["kind"] == "Action"}

    def _refuted_in_closure(self, action_id: str) -> set[str]:
        """Refuted assumptions this action and all its upstream actions depend on."""
        closure = self.g.upstream(action_id, ("REQUIRES",))
        return {a for a in closure if self.g.get(a)["kind"] == "Assumption"
                and self.assumption_status(a) == "refuted"}

    def action_state(self, action_id: str) -> str:
        """done | blocked | needs_verification | ready | waiting."""
        node = self.g.get(action_id)
        if node.get("status") == "done":
            return "done"
        if self._refuted_in_closure(action_id):
            return "blocked"
        for dep in self._action_deps(action_id):
            if self.g.get(dep).get("status") != "done":
                return "waiting"
        statuses = {self.assumption_status(a) for a in self._required_assumptions(action_id)}
        if "untested" in statuses and self.policy.verify_untested:
            return "needs_verification"
        return "ready"

    def _all_actions(self) -> list[dict]:
        return sorted(self.g.nodes("Action"), key=lambda n: id_key(n["id"]))

    def _goal_for(self, action_id: str) -> str | None:
        goals = [e["dst"] for e in self.g.edges("IMPLEMENTS") if e["src"] == action_id]
        return goals[0] if goals else None

    # ------------------------------------------------------------------ metrics
    def coverage(self, goal_id: str | None = None) -> float:
        actions = [a for a in self._all_actions()
                   if goal_id is None or goal_id in {e["dst"] for e in self.g.edges("IMPLEMENTS")
                                                     if e["src"] == a["id"]}]
        required = set()
        for a in actions:
            required |= self._required_assumptions(a["id"])
        if not required:
            return 1.0
        valid = sum(1 for a in required if self.assumption_status(a) == "valid")
        return valid / len(required)

    def risk(self, goal_id: str | None = None) -> float:
        """Sum of uncertainty-weighted cost of actions whose assumptions are not validated."""
        total = 0.0
        for a in self._all_actions():
            if goal_id is not None and self._goal_for(a["id"]) != goal_id:
                continue
            if a.get("status") == "done":
                continue
            for assumption in self._required_assumptions(a["id"]):
                if self.assumption_status(assumption) == "valid":
                    continue
                node = self.g.get(assumption)
                downstream = len(self._downstream_actions(a["id"])) + 1
                total += float(node.get("uncertainty", 0.5)) * float(a.get("cost", 1.0)) * downstream
        return round(total, 4)

    def blocked_actions(self) -> list[str]:
        return [a["id"] for a in self._all_actions() if self.action_state(a["id"]) == "blocked"]

    def runnable_actions(self) -> list[str]:
        return [a["id"] for a in self._all_actions() if self.action_state(a["id"]) == "ready"]

    # ------------------------------------------------------------------ decision
    def decide(self, goal_id: str | None = None) -> Decision:
        actions = [a for a in self._all_actions()
                   if goal_id is None or self._goal_for(a["id"]) == goal_id]
        if not actions:
            return Decision("stop", "no actions for goal", goal=goal_id)

        states = {a["id"]: self.action_state(a["id"]) for a in actions}
        blocked = sorted((aid for aid, s in states.items() if s == "blocked"), key=id_key)
        runnable = sorted((aid for aid, s in states.items() if s == "ready"), key=id_key)
        waiting = sorted((aid for aid, s in states.items() if s == "waiting"), key=id_key)
        needs = sorted((aid for aid, s in states.items() if s == "needs_verification"), key=id_key)
        done = [aid for aid, s in states.items() if s == "done"]

        if len(done) == len(actions):
            return Decision("done", "all actions done", goal=goal_id,
                            coverage=self.coverage(goal_id), risk=0.0)

        # A refuted assumption blocks its actions immediately, even if other checks
        # are still open. Re-plan before spending more effort.
        refuted = sorted({a for a in self._all_assumptions() if self.assumption_status(a) == "refuted"},
                         key=id_key)
        goal_blocked = sorted({e["src"] for e in self.g.edges("BLOCKS")
                               if (goal_id is None or e["dst"] == goal_id)
                               and self.assumption_status(e["src"]) in ("refuted", "superseded")},
                              key=id_key)
        if blocked:
            return Decision("replan", "refuted assumption blocks: " + ", ".join(blocked),
                            goal=goal_id, assumption=refuted[0] if refuted else None,
                            blocked_actions=blocked, coverage=self.coverage(goal_id),
                            risk=self.risk(goal_id))
        if goal_blocked and not runnable and not needs:
            return Decision("replan", "goal blocked by: " + ", ".join(goal_blocked),
                            goal=goal_id, assumption=goal_blocked[0], blocked_actions=blocked,
                            coverage=self.coverage(goal_id), risk=self.risk(goal_id))

        # Verify the highest-leverage untested assumption before acting.
        candidates = self._checks_for_actions(actions)
        if candidates:
            best = candidates[0]
            return Decision("verify", f"verify {best['assumption']} before acting",
                            goal=goal_id, assumption=best["assumption"], check=best["check"],
                            blocked_actions=blocked, runnable_actions=runnable,
                            coverage=self.coverage(goal_id), risk=self.risk(goal_id),
                            details={"leverage": best["leverage"], "check_cost": best["cost"]})

        if runnable:
            return Decision("act", "ready actions: " + ", ".join(runnable), goal=goal_id,
                            action=runnable[0], runnable_actions=runnable,
                            next_actions=runnable, coverage=self.coverage(goal_id),
                            risk=self.risk(goal_id))

        if waiting:
            return Decision("stop", "actions wait on incomplete dependencies: " + ", ".join(waiting),
                            goal=goal_id, blocked_actions=waiting,
                            coverage=self.coverage(goal_id), risk=self.risk(goal_id))

        return Decision("stop", "no runnable actions, checks, or replan path",
                        goal=goal_id, blocked_actions=blocked,
                        coverage=self.coverage(goal_id), risk=self.risk(goal_id))

    def _all_assumptions(self) -> list[str]:
        return [n["id"] for n in self.g.nodes("Assumption")]

    def _checks_for_actions(self, actions: list[dict]) -> list[dict]:
        """Rank available checks by leverage: actions/uncertainty/downstream cost per check cost."""
        if not self.policy.verify_untested:
            return []
        blocked_by: dict[str, list[str]] = {}
        for a in actions:
            if a.get("status") == "done":
                continue
            for assumption in self._required_assumptions(a["id"]):
                if self.assumption_status(assumption) == "untested":
                    blocked_by.setdefault(assumption, []).append(a["id"])
        candidates = []
        for assumption, action_ids in blocked_by.items():
            node = self.g.get(assumption)
            uncertainty = float(node.get("uncertainty", 0.5))
            downstream = sum(len(self._downstream_actions(a)) + 1 for a in action_ids)
            action_cost = sum(float(self.g.get(a).get("cost", 1.0)) for a in action_ids)
            for check in self.g.checks_for(assumption):
                cost = float(check.get("cost", 1.0))
                if cost > self.policy.max_check_cost:
                    continue
                leverage = (uncertainty * action_cost * downstream) / max(cost, 0.001)
                candidates.append({"assumption": assumption, "check": check["id"],
                                   "cost": cost, "leverage": round(leverage, 4),
                                   "actions": sorted(action_ids)})
        candidates.sort(key=lambda c: (-c["leverage"], id_key(c["assumption"]), id_key(c["check"])))
        return candidates

    # ------------------------------------------------------------------ apply
    def record_check(self, check_id: str, passed: bool, note: str = "", agent: str | None = None) -> dict:
        """Record a check result as evidence and update its assumptions."""
        check = self.g.get(check_id)
        ev = self.g.add_evidence(
            self.g.store.next_id("ev"), note or f"{check['text']}: {'pass' if passed else 'fail'}",
            check_id=check_id, supports=[], refutes=[], agent=agent)
        affected = []
        for assumption, rel in ((e["src"], e["rel"]) for e in self.g.edges()
                                if e["dst"] == check_id and e["rel"] == "VALIDATED_BY"):
            affected.append(assumption)
            self.g.link(ev, "SUPPORTS" if passed else "REFUTES", assumption)
            self.g.set_status(assumption, "valid" if passed else "refuted")
        return {"evidence": ev, "check": check_id, "passed": passed, "assumptions": affected}

    def complete_action(self, action_id: str, note: str = "") -> dict:
        state = self.action_state(action_id)
        if state == "done":
            return {"id": action_id, "status": "done", "already": True}
        if state != "ready":
            return {"id": action_id, "status": self.g.get(action_id).get("status"), "refused": state}
        self.g.set_status(action_id, "done")
        out = None
        if note:
            out = self.g.add_outcome(self.g.store.next_id("out"), action_id, note)
        return {"id": action_id, "status": "done", "outcome": out}
