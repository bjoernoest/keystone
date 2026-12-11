"""Scripted (LLM-free) run of a scenario file.

This is the deterministic backbone of the demo: the same graph operations the
LLM agents perform, driven from ``scenario.yaml``. Agents coordinate only
through ``next_step``; the runner never picks work for them. Because the clock
is simulated, two runs produce byte-identical stores.

Phases:
  1. Researcher records facts and assumptions; Analyst records decisions and tasks.
  2. Swarm loop: agents call next_step until everyone is idle (assumptions are
     re-confirmed, all 8 tasks get done).
  3. The world changes (a source file is replaced); ``check`` runs.
  4. Swarm loop again: re-checks first, contradictions invalidate, the Analyst
     re-plans, workers redo only the reopened tasks.
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml

from .paths import repo_dir
from .core import Plumbline, id_key
from .sources import file as file_src

DEMO_DIR = repo_dir("demo")
START = 1_796_000_000.0  # fixed simulated epoch, so runs are reproducible


class SimClock:
    def __init__(self, t: float = START):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def tick(self, s: float = 1.0) -> None:
        self.t += s


ROLES = {
    "researcher": ["verify"],
    "analyst": [],          # re-plans when decisions become invalid (event-driven)
    "worker-1": ["redo_task", "do_task"],
    "worker-2": ["redo_task", "do_task"],
}


@dataclass
class Run:
    scenario: dict
    workdir: Path
    rx: Plumbline
    clock: SimClock
    say: Callable[[str], None]
    ids: dict[str, str] = field(default_factory=dict)       # key -> id
    re_checks: int = 0
    redone: list[str] = field(default_factory=list)
    why_at_reopen: list[str] = field(default_factory=list)
    log: list[dict] = field(default_factory=list)

    def key(self, node_id: str) -> str:
        return next((k for k, v in self.ids.items() if v == node_id), node_id)

    def keys(self, ids) -> list[str]:
        return [self.key(i) for i in ids]


# ---------------------------------------------------------------------- phases
def load_scenario(path: Path | str) -> dict:
    """Load a scenario. A variant names a ``base`` scenario and overrides top-level keys
    (typically change, recheck, replan, expected); the graph and docs come from the base."""
    path = Path(path).resolve()
    sc = yaml.safe_load(path.read_text())
    own_change = "change" in sc
    if "base" in sc:
        base = load_scenario(path.parent / sc.pop("base"))
        sc = {**base, **sc}
    else:
        sc["_docs_dir"] = str(path.parent)
    if own_change:  # change files resolve relative to the file that defines the change
        sc["_change_dir"] = str(path.parent)
    sc["_path"] = str(path)
    return sc


def prepare_workdir(scenario: dict, workdir: Path) -> None:
    """Copy the scenario's brief and source documents into the run directory.

    ``source_dir`` (default ``vendor-docs``) is copied to ``docs/``; scenarios may
    name their own folder, e.g. a research scenario using ``papers``.
    """
    base = Path(scenario["_docs_dir"])
    source_dir = scenario.get("source_dir", "vendor-docs")
    workdir.mkdir(parents=True, exist_ok=True)
    shutil.copy(base / "brief.md", workdir / "brief.md")
    if (workdir / "docs").exists():
        shutil.rmtree(workdir / "docs")
    shutil.copytree(base / source_dir, workdir / "docs")


def build(run: Run) -> None:
    sc, rx, ids = run.scenario, run.rx, run.ids
    run.say("1. Researcher reads the brief and source documents and records facts with their sources")
    for k, f in sc["facts"].items():
        ids[k] = rx.remember(f["text"], [file_src(f["source"])])
        run.clock.tick()
    for k, a in sc["assumptions"].items():
        ids[k] = rx.assume(a["text"], [ids[s] for s in a.get("supported_by", [])])
        run.clock.tick()
    run.say(f"   {len(sc['facts'])} facts, {len(sc['assumptions'])} assumptions")
    run.say("2. Analyst evaluates the evidence, makes a recommendation and splits the work into tasks")
    for k, d in sc["decisions"].items():
        ids[k] = rx.decide(d["text"], [ids[r] for r in d["rests_on"]])
        run.clock.tick()
    for k, t in sc["tasks"].items():
        ids[k] = rx.add_task(t["text"], ids[t["implements"]], [ids[x] for x in t.get("depends_on", [])])
        run.clock.tick()
    run.say(f"   {len(sc['decisions'])} decisions, {len(sc['tasks'])} tasks")


def swarm(run: Run, phase: str) -> None:
    """Round-robin over agents; each takes whatever next_step gives it, until all are idle."""
    rx = run.rx
    while True:
        busy = False
        for agent, accept in ROLES.items():
            if not accept:
                continue
            step = rx.next_step(agent, lease=120, accept=accept)
            run.clock.tick()
            if step["action"] == "idle":
                continue
            busy = True
            run.log.append({"phase": phase, "agent": agent, "action": step["action"], "id": run.key(step["id"])})
            if step["action"] == "verify":
                recheck(run, agent, step)
            else:
                out = f"{'Redone' if step['action'] == 'redo_task' else 'Done'}: {step['text']}"
                rx.complete(agent, step["id"], [out])
                if step["action"] == "redo_task":
                    run.redone.append(step["id"])
                    run.say(f"   {agent} redoes {run.key(step['id'])}: {rx.get(step['id'])['text']}")
            run.clock.tick(5)
        if not busy:
            return


def recheck(run: Run, agent: str, step: dict) -> None:
    rx, sc, ids = run.rx, run.scenario, run.ids
    key = run.key(step["id"])
    verdict = (sc.get("recheck") or {}).get(key) if run.ids.get("__changed__") else None
    if run.ids.get("__changed__"):
        run.re_checks += 1
    if not verdict or verdict.get("holds", True):
        rx.verify(step["id"], True, note=f"re-read by {agent}")
        if run.ids.get("__changed__"):
            run.say(f"   {agent} re-checks {key}: still holds")
        return
    nf = verdict["new_fact"]
    new = ids[nf["key"]] = rx.remember(nf["text"], [file_src(nf["source"])])
    run.say(f"6. {agent} re-checks {key} and finds: \"{nf['text']}\"")
    if step["kind"] == "Fact":
        rx.verify(step["id"], False, note=f"disproved by {nf['key']}")
    for old in verdict.get("refutes", []):
        rx.verify(ids[old], False, note=f"disproved by {nf['key']}")
    targets = [ids[a] for a in verdict.get("contradicts", [])]
    if step["kind"] == "Assumption":
        targets.append(step["id"])
    invalidated, reopened = [], []
    for a in targets:
        res = rx.contradict(new, a)
        invalidated += res["invalidated"]
        reopened += res["reopened"]
    if targets:
        run.say(f"7. {', '.join(run.keys(targets))} contradicted -> invalid: "
                f"{', '.join(run.keys(invalidated)) or '-'}; reopened: {', '.join(run.keys(reopened)) or '-'}")
    if reopened:
        run.why_at_reopen = path_to_source(run, reopened[0])
    replan(run)


def path_to_source(run: Run, start: str) -> list[str]:
    """Shortest dependency path from ``start`` to the source that changed.

    After a re-plan the task points at the new decision, so the live graph no longer reaches
    the old one. In that case the logged ``implements`` move supplies the decision the task
    had when it reopened, and the chain continues from there.
    """
    target_ref = run.scenario["change"]["copy"]["to"]

    def from_node(root: str) -> list[str]:
        w = run.rx.why(root)
        refs = {n["id"]: n.get("ref") for n in w["chain"] if n["label"] == "Source"}
        nxt: dict[str, list[str]] = {}
        for e in w["edges"]:
            nxt.setdefault(e["from"], []).append(e["to"])
        paths, seen = [[root]], {root}
        while paths:
            path = paths.pop(0)
            if refs.get(path[-1]) == target_ref:
                return [run.key(n) for n in path[:-1]] + [target_ref]
            for n in sorted(nxt.get(path[-1], []), key=id_key):
                if n not in seen:
                    seen.add(n)
                    paths.append(path + [n])
        return []

    path = from_node(start)
    if path:
        return path
    moved = run.rx.store.q(
        "MATCH (c:Change {field: 'implements'})-[:ON]->(:R {id: $id}) "
        "RETURN c.from AS old ORDER BY c.seq DESC LIMIT 1", id=start)
    if moved:
        tail = from_node(moved[0]["old"])
        if tail:
            return [run.key(start), *tail]
    return []


def replan(run: Run) -> None:
    rx, sc, ids = run.rx, run.scenario, run.ids
    plan = sc.get("replan") or {}
    for k, d in plan.items():
        if k == "retitle":
            continue
        ids[k] = rx.decide(d["text"], [ids[r] for r in d["rests_on"]], supersedes=ids.get(d.get("supersedes")))
        run.say(f"8. Analyst re-plans: {k} \"{d['text']}\" supersedes {d.get('supersedes')}")
        for t, text in (plan.get("retitle") or {}).items():
            rx.retitle(ids[t], text, cause=ids[k])


def apply_change(run: Run) -> dict:
    ch = run.scenario["change"]
    run.say(f"4. The world changes: {ch['description']}")
    shutil.copy(Path(run.scenario["_change_dir"]) / ch["copy"]["from"], run.workdir / ch["copy"]["to"])
    run.ids["__changed__"] = "yes"
    marker = run.rx.store.q("MATCH (m:Meta) RETURN m.seq AS s")[0]["s"]
    rep = run.rx.check()
    run.clock.tick()
    run.say(f"5. plumbline check: stale {', '.join(run.keys(rep['stale']))}; "
            f"at risk {', '.join(run.keys(rep['at_risk']))}. Nothing reopened yet.")
    return {"marker": marker, "check": rep}


# ---------------------------------------------------------------------- results
def collect(run: Run, marker: int, check: dict, riskiest_first: str) -> dict:
    q = run.rx.store.q
    changes = q("MATCH (c:Change)-[:ON]->(n) WHERE c.seq > $m AND c.field = 'status' "
                "RETURN n.id AS id, c.to AS to, [l IN labels(n) WHERE l <> 'R'][0] AS label", m=marker)

    def became(status, label=None):
        return sorted({run.key(c["id"]) for c in changes
                       if c["to"] == status and (label is None or c["label"] == label)}, key=id_key)

    tasks = [k for k in run.scenario["tasks"]]
    reopened = became("reopened")
    return {
        "stale_after_check": run.keys(check["stale"]),
        "at_risk_after_check": run.keys(check["at_risk"]),
        "reopened_after_check": [],  # check() never reopens; asserted by the propagation tests
        "riskiest_first": riskiest_first,
        "contradicted": became("contradicted"),
        "invalidated": became("invalid"),
        "reopened": reopened,
        "untouched": [t for t in tasks if t not in reopened],
        "re_checks": run.re_checks,
        "superseded": became("superseded", "Decision"),
        "outputs_superseded": became("superseded", "Fact"),
        "redone": run.keys(run.redone),
    }


def compare(result: dict, expected: dict) -> list[str]:
    diffs = []
    for k, want in expected.items():
        got = result.get(k)
        if isinstance(want, list):
            ok = sorted(got or []) == sorted(want)
        else:
            ok = got == want
        if not ok:
            diffs.append(f"{k}: expected {want!r}, got {got!r}")
    return diffs


def run_scenario(scenario_path: Path | str | None = None, workdir: Path | str | None = None,
                 say: Callable[[str], None] = print, store_name: str = "plumbline-demo.rl",
                 store_path: Path | str | None = None) -> dict:
    scenario = load_scenario(scenario_path or DEMO_DIR / "scenario.yaml")
    workdir = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="plumbline-demo-"))
    prepare_workdir(scenario, workdir)
    store = Path(store_path) if store_path else workdir / store_name
    if store.exists():
        store.unlink()
    clock = SimClock()
    rx = Plumbline(str(store), root=workdir, clock=clock)
    run = Run(scenario, workdir, rx, clock, say)
    try:
        build(run)
        first = rx.riskiest(1)
        riskiest_first = run.key(first[0]["id"]) if first else None
        say(f"3. Agents work via next_step. riskiest() ranks {riskiest_first} first "
            f"(exposure {first[0]['exposure'] if first else 0}); it is re-checked first.")
        swarm(run, "initial")
        done = sum(1 for k in scenario["tasks"] if rx.get(run.ids[k])["status"] == "done")
        say(f"   all assumptions re-confirmed, {done}/{len(scenario['tasks'])} tasks done")
        ch = apply_change(run)
        swarm(run, "after_change")
        result = collect(run, ch["marker"], ch["check"], riskiest_first)
        if run.why_at_reopen:
            say(f"9. why({run.why_at_reopen[0]}) at the moment it reopened: {' -> '.join(run.why_at_reopen)}")
        result["why_at_reopen"] = run.why_at_reopen
        result["store"] = str(store)
        result["fingerprint"] = rx.store.fingerprint()
        result["log"] = run.log
        result["ids"] = {k: v for k, v in run.ids.items() if not k.startswith("__")}
        return result
    finally:
        rx.close()


def _agent_run(args: Any, scenario_path: Path, scenario: dict, say) -> dict | None:
    """Run the model-driven harness if requested; None means: use the scripted run."""
    import asyncio

    from .agents.harness import run_agents
    from .agents.llm import AnthropicLLM, RecordingLLM, ReplayLLM

    recording = Path(args.recording) if args.recording else \
        DEMO_DIR / "recordings" / f"{scenario['name']}.jsonl"
    if args.replay:
        if not recording.exists():
            say(f"(no recording {recording.name} yet: running the scripted agents instead)")
            return None
        llm = ReplayLLM(recording)
        say(f"Replaying {recording.name}: recorded with {llm.name}, no API calls.")
    elif args.agents == "rule":
        from .agents.rule import RuleLLM
        llm = RuleLLM(scenario)
    elif args.agents == "mock":
        from .agents.mock import MockLLM
        llm = MockLLM(scenario, pace=args.pace)
        say("MOCK RUN: an offline stand-in plays the agents' model (no Claude, no API key).")
    elif args.agents == "llm":
        llm = AnthropicLLM()
    else:
        return None
    if args.record and not args.replay:
        llm = RecordingLLM(llm, recording)
        say(f"Recording model calls to {recording}")
    order = recording.with_suffix(".order.json")
    record_order = args.record or args.replay
    trace = None if args.quiet or not (args.trace or args.agents in ("mock", "llm")) else Tracer()
    pace = args.pace if args.agents == "mock" else 0.0

    def ready(url: str) -> None:
        say(f"\n   Live graph view: {url}  (press Live in the page)\n")

    async def linger(result: dict) -> None:
        if args.serve and not args.no_wait:
            say(f"\n   Run finished. The viewer stays at http://127.0.0.1:{args.serve}/viewer, "
                "press Ctrl+C to stop.")
            await asyncio.Event().wait()

    try:
        return asyncio.run(run_agents(llm, scenario_path, args.workdir, say=say,
                                      order_path=order if record_order else None, replay_order=args.replay,
                                      trace=trace, serve_port=args.serve, pause=2.0 * pace if args.serve else pace,
                                      on_ready=ready, after_run=linger))
    except KeyboardInterrupt:
        say("\nStopped.")
        return {"stopped": True}


class Tracer:
    """Prints what each agent is handed, says and does, as it happens (one colour per agent)."""

    COLOURS = {"researcher": "36", "analyst": "35", "worker-1": "33", "worker-2": "32"}
    KINDS = {"gets": "▶", "says": "💬", "tool": "  ↳", "notice": "⚠"}

    def __init__(self):
        import sys
        import time

        self.t0 = time.monotonic()
        self.time = time.monotonic
        self.colour = sys.stdout.isatty()

    def __call__(self, agent: str, kind: str, text: str) -> None:
        name = f"{agent:<10}"
        if self.colour:
            name = f"\033[{self.COLOURS.get(agent, '37')}m{name}\033[0m"
        line = text if len(text) <= 240 else text[:239] + "…"
        print(f"   {self.time() - self.t0:5.1f}s {name} {self.KINDS.get(kind, kind)} {line}", flush=True)


def main(args: Any) -> int:
    say = (lambda s: None) if args.quiet else print
    if args.scenario:
        scenario_path = Path(args.scenario)
    elif getattr(args, "research", False):
        scenario_path = DEMO_DIR / "research" / "scenario.yaml"
    elif getattr(args, "software", False):
        scenario_path = DEMO_DIR / "software" / "scenario.yaml"
    else:
        scenario_path = DEMO_DIR / "scenario.yaml"
    scenario = load_scenario(scenario_path)
    result = _agent_run(args, scenario_path, scenario, say)
    if result and result.get("stopped"):
        return 0
    if result is None:
        result = run_scenario(scenario_path, args.workdir, say=say)
    expected = scenario.get("expected", {})
    diffs = compare(result, expected)
    print()
    print(f"Result vs ground truth ({scenario_path.name}):")
    rows = [("contradicted", "contradicted"), ("decisions invalid", "invalidated"),
            ("tasks reopened", "reopened"), ("tasks untouched", "untouched"), ("re-checks", "re_checks")]
    for label, k in rows:
        got = result[k]
        n = got if isinstance(got, int) else len(got)
        mark = "ok" if not any(d.startswith(k + ":") for d in diffs) else "MISMATCH"
        print(f"  {label:<18} {n:>3}   {mark}")
    if "stats" in result:
        st = result["stats"]
        print(f"\nAgents ({result['model']}): {st['llm_calls']} model calls, {st['tool_calls']} tool calls, "
              f"{st['tool_errors']} tool errors, {st['unresolved_turns']} unresolved turns; "
              f"after the change: {st['recheck_llm_calls']} calls re-checking, "
              f"{st['rework_llm_calls']} calls redoing work")
    print(f"  store: {result['store']}")
    if diffs:
        print("\nMismatches:", *diffs, sep="\n  ")
        return 1
    print("\nAll expectations met.")
    return 0


if __name__ == "__main__":
    sys.exit(main(type("A", (), {"quiet": False, "scenario": None, "workdir": None, "replay": False,
                                 "agents": "scripted", "record": False, "recording": None})()))
