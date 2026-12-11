"""The same LangGraph agent team with three different memories.

A small team (research -> plan -> work -> answer) chooses a database for the
fictional "Atlas" project. After the work is done, one vendor quietly changes
its license. The *same* LangGraph graph then runs again, with:

  plain      LangGraph's InMemoryStore: facts and plan stored as plain records.
  redo-all   InMemoryStore plus a hash of every document: any change -> re-check
             everything and redo the whole plan.
  plumbline  Plumbline as the memory: facts linked to their sources, the plan
             linked to the facts it rests on.

The "model" is offline: its judgments come from the scenario file (demo/scenario.yaml),
so the run is deterministic and needs no API key. Every judgment is counted as one
model call, which is what each memory would cost with a real LLM.

Run:  python examples/langgraph/plumbline_team.py [--scenario FILE] [--all] [--mermaid]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import operator
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.store.memory import InMemoryStore

from plumbline import Plumbline
from plumbline import sources as src
from plumbline.demo import DEMO_DIR, load_scenario, prepare_workdir

QUESTION = "Which database does Atlas use, and is the setup work still correct?"


# ============================================================================ the "model"
class Brain:
    """Offline stand-in for the LLM. Same judgments for every memory, each one counted."""

    def __init__(self, scenario: dict, workdir: Path):
        self.sc, self.workdir = scenario, workdir
        self.calls = 0
        self.changed = src.digest((Path(scenario["_change_dir"]) / scenario["change"]["copy"]["from"]).read_text())
        self.recommendation = None

    def _call(self) -> None:
        self.calls += 1

    def research(self) -> list[dict]:
        """Read the brief and vendor docs; return facts with the file each came from."""
        self._call()
        return [{"key": k, "text": f["text"], "source": f["source"]} for k, f in self.sc["facts"].items()]

    def plan(self) -> dict:
        """Turn facts into assumptions, decisions and tasks."""
        self._call()
        return {"assumptions": self.sc["assumptions"], "decisions": self.sc["decisions"], "tasks": self.sc["tasks"]}

    def execute(self, task_key: str, redo: bool) -> str:
        self._call()
        table = self.sc.get("redo_deliverables" if redo else "deliverables") or {}
        return table.get(task_key) or f"Done: {self.sc['tasks'][task_key]['text']}"

    def recheck(self, fact_key: str) -> dict | None:
        """Re-read a fact's source. None: it still holds. Otherwise what the source says now."""
        self._call()
        verdict = (self.sc.get("recheck") or {}).get(fact_key)
        source = self.workdir / self.sc["facts"][fact_key]["source"]
        if verdict and not verdict.get("holds", True) and source.exists() and \
                src.digest(source.read_text()) == self.changed:
            return verdict
        return None

    def replan(self) -> dict:
        self._call()
        plan = self.sc.get("replan") or {}
        for k, d in plan.items():
            if k != "retitle":
                self.recommendation = d["text"]
        return plan

    def answer(self, recommendation: str, basis: str) -> str:
        self._call()
        return f"{recommendation}. {basis}".strip()


# ============================================================================ memories
class PlainMemory:
    """LangGraph's InMemoryStore: records with no idea where they came from or what rests on them."""

    name = "plain LangGraph store"

    def __init__(self, workdir: Path, scenario: dict):
        self.store, self.sc = InMemoryStore(), scenario

    def store_facts(self, facts):
        for f in facts:
            self.store.put(("facts",), f["key"], {"text": f["text"], "source": f["source"]})

    def store_plan(self, plan):
        for k, d in plan["decisions"].items():
            self.store.put(("decisions",), k, {"text": d["text"], "status": "valid"})
        for k, t in plan["tasks"].items():
            self.store.put(("tasks",), k, {"text": t["text"], "status": "open"})

    def pending_tasks(self):
        return [(i.key, False) for i in self.store.search(("tasks",), limit=100) if i.value["status"] != "done"]

    def complete(self, key, output):
        v = self.store.get(("tasks",), key).value
        self.store.put(("tasks",), key, {**v, "status": "done", "output": output})

    def detect_changes(self) -> list[str]:
        return []          # nothing links a record to its source: a changed file is invisible

    def apply_verdict(self, key, verdict, brain):  # never reached
        return []

    def needs_replan(self) -> bool:
        return False

    def replan(self, plan):
        pass

    def recommendation(self) -> tuple[str, str]:
        return self.store.get(("decisions",), "d_rec").value["text"], "(no record of what this rests on)"


class RedoAllMemory(PlainMemory):
    """InMemoryStore plus a hash per document. Any change: re-check every fact, redo the whole plan."""

    name = "store + redo everything"

    def __init__(self, workdir: Path, scenario: dict):
        super().__init__(workdir, scenario)
        self.workdir = workdir
        self.hashes = self._hash_all()
        self.replan_needed = False

    def _hash_all(self) -> str:
        files = sorted(p for p in self.workdir.rglob("*.md"))
        return hashlib.sha256(b"".join(src.digest(p.read_text()).encode() for p in files)).hexdigest()

    def detect_changes(self) -> list[str]:
        now = self._hash_all()
        if now == self.hashes:
            return []
        self.hashes = now
        return [i.key for i in self.store.search(("facts",), limit=100)]   # don't know which: all of them

    def apply_verdict(self, key, verdict, brain):
        if verdict:
            self.store.put(("facts",), key, {**self.store.get(("facts",), key).value, "text": verdict["new_fact"]["text"]})
        self.replan_needed = True          # no dependency information: assume the whole plan is affected
        return []

    def needs_replan(self) -> bool:
        return self.replan_needed

    def replan(self, plan):
        self.replan_needed = False
        for k, d in plan.items():
            if k != "retitle":
                self.store.put(("decisions",), d["supersedes"], {"text": d["text"], "status": "valid"})
        for k in [i.key for i in self.store.search(("tasks",), limit=100)]:
            v = self.store.get(("tasks",), k).value
            self.store.put(("tasks",), k, {**v, "status": "open", "redo": True,
                                           "text": (plan.get("retitle") or {}).get(k, v["text"])})

    def pending_tasks(self):
        return [(i.key, bool(i.value.get("redo"))) for i in self.store.search(("tasks",), limit=100)
                if i.value["status"] != "done"]


class PlumblineMemory:
    """Plumbline: every fact linked to its source, every decision and task to what it rests on."""

    name = "Plumbline"

    def __init__(self, workdir: Path, scenario: dict):
        self.rx = Plumbline(str(workdir / "team.rl"), root=workdir)
        self.sc, self.ids = scenario, {}
        self.key_of = lambda i: next((k for k, v in self.ids.items() if v == i), i)

    def store_facts(self, facts):
        for f in facts:
            self.ids[f["key"]] = self.rx.remember(f["text"], [self.rx.file(f["source"])])

    def store_plan(self, plan):
        for k, a in plan["assumptions"].items():
            self.ids[k] = self.rx.assume(a["text"], [self.ids[s] for s in a.get("supported_by", [])])
        for k, d in plan["decisions"].items():
            self.ids[k] = self.rx.decide(d["text"], [self.ids[r] for r in d["rests_on"]])
        for k, t in plan["tasks"].items():
            self.ids[k] = self.rx.add_task(t["text"], self.ids[t["implements"]],
                                           [self.ids[x] for x in t.get("depends_on", [])])

    def pending_tasks(self):
        """The next task, as next_step decides (reopened work first, then ready open tasks).
        next_step also claims it, so in a team no two workers would take the same task."""
        step = self.rx.next_step("worker", accept=["redo_task", "do_task"])
        if step["action"] == "idle":
            return []
        return [(self.key_of(step["id"]), step["action"] == "redo_task")]

    def complete(self, key, output):
        self.rx.complete("worker", self.ids[key], [output])

    def detect_changes(self) -> list[str]:
        self.rx.check()
        return [self.key_of(r["id"]) for r in self.rx.stale() if r["stale_from"] == "source"]

    def apply_verdict(self, key, verdict, brain):
        fid = self.ids[key]
        if not verdict:
            self.rx.verify(fid, True)       # restores everything that was only stale because of it
            return []
        nf = verdict["new_fact"]
        new = self.ids[nf["key"]] = self.rx.remember(nf["text"], [self.rx.file(nf["source"])])
        self.rx.verify(fid, False)
        reopened = []
        for a in verdict.get("contradicts", []):
            reopened += self.rx.contradict(new, self.ids[a])["reopened"]
        return [self.key_of(t) for t in reopened]

    def needs_replan(self) -> bool:
        return bool(self.rx.store.q("MATCH (:Task)-[:IMPLEMENTS]->(d:Decision {status: 'invalid'}) RETURN d.id LIMIT 1"))

    def replan(self, plan):
        for t, text in (plan.get("retitle") or {}).items():
            self.rx.retitle(self.ids[t], text)
        for k, d in plan.items():
            if k != "retitle":
                self.ids[k] = self.rx.decide(d["text"], [self.ids[r] for r in d["rests_on"]],
                                             supersedes=self.ids[d["supersedes"]])

    def recommendation(self) -> tuple[str, str]:
        rec = next(r for r in self.rx.recall("Recommend", 10, kinds=["Decision"]) if r["status"] == "valid")
        why = self.rx.why(rec["id"])
        files = sorted({n["ref"] for n in why["chain"] if n["label"] == "Source" and n["kind"] == "file"})
        return rec["text"], f"Rests on: {', '.join(files)}."


# ============================================================================ the LangGraph team
class TeamState(TypedDict, total=False):
    phase: str                                   # "build" or "after_change"
    recheck: list[str]                           # fact keys to re-check
    answer: str
    log: Annotated[list[str], operator.add]      # each node appends what it did


def build_team(memory, brain: Brain):
    """research -> plan -> work -> answer; after a change: watch -> recheck -> (replan) -> work -> answer."""

    def research(state: TeamState):
        facts = brain.research()
        memory.store_facts(facts)
        return {"log": [f"research: {len(facts)} facts recorded"]}

    def plan(state: TeamState):
        p = brain.plan()
        memory.store_plan(p)
        return {"log": [f"plan: {len(p['decisions'])} decisions, {len(p['tasks'])} tasks"]}

    def work(state: TeamState):
        done = []
        while pending := memory.pending_tasks():
            key, redo = pending[0]
            memory.complete(key, brain.execute(key, redo))
            done.append(("redo " if redo else "") + key)
        return {"log": [f"work: {', '.join(done) or 'nothing to do'}"]}

    def watch(state: TeamState):
        stale = memory.detect_changes()
        return {"recheck": stale, "log": [f"watch: {len(stale)} item(s) to re-check" if stale else
                                          "watch: no stale knowledge detected"]}

    def recheck(state: TeamState):
        lines = []
        for key in state.get("recheck", []):
            verdict = brain.recheck(key)
            reopened = memory.apply_verdict(key, verdict, brain)
            if verdict:
                lines.append(f"{key} disproved ({verdict['new_fact']['text']})"
                             + (f", reopened {', '.join(reopened)}" if reopened else ""))
        return {"log": [f"recheck {len(state.get('recheck', []))}: " + ("; ".join(lines) or "all still hold")]}

    def replan(state: TeamState):
        memory.replan(brain.replan())
        return {"log": [f"replan: {brain.recommendation or 'recommendation unchanged'}"]}

    def answer(state: TeamState):
        rec, basis = memory.recommendation()
        return {"answer": brain.answer(rec, basis), "log": ["answer"]}

    g = StateGraph(TeamState)
    for name, fn in [("research", research), ("plan", plan), ("work", work), ("watch", watch),
                     ("recheck", recheck), ("replan", replan), ("answer", answer)]:
        g.add_node(name, fn)
    g.add_conditional_edges(START, lambda s: s["phase"], {"build": "research", "after_change": "watch"})
    g.add_edge("research", "plan")
    g.add_edge("plan", "work")
    g.add_edge("work", "answer")
    g.add_conditional_edges("watch", lambda s: "recheck" if s.get("recheck") else "answer",
                            {"recheck": "recheck", "answer": "answer"})
    g.add_conditional_edges("recheck", lambda s: "replan" if memory.needs_replan() else "work",
                            {"replan": "replan", "work": "work"})
    g.add_edge("replan", "work")
    g.add_edge("answer", END)
    return g.compile()


# ============================================================================ run and compare
def run(memory_cls, scenario: dict, workdir: Path) -> dict:
    prepare_workdir(scenario, workdir)
    brain = Brain(scenario, workdir)
    memory = memory_cls(workdir, scenario)
    team = build_team(memory, brain)
    first = team.invoke({"phase": "build", "log": []})
    calls_before = brain.calls
    ch = scenario["change"]["copy"]
    shutil.copy(Path(scenario["_change_dir"]) / ch["from"], workdir / ch["to"])     # the world changes
    second = team.invoke({"phase": "after_change", "log": []})
    redone = [line for line in second["log"] if line.startswith("work:")]
    redone = [x for x in (redone[0][6:].split(", ") if redone else []) if x.startswith("redo ")]
    rechecks = sum(int(line.split()[1].rstrip(":")) for line in second["log"] if line.startswith("recheck "))
    truth = set(scenario.get("truly_affected", scenario["expected"]["reopened"]))
    redone_keys = {x[5:] for x in redone}
    result = {
        "memory": memory.name, "answer_before": first["answer"], "answer": second["answer"],
        "log": second["log"], "rechecks": rechecks, "redone": sorted(redone_keys),
        "missed": sorted(truth - redone_keys), "wasted": sorted(redone_keys - truth),
        "calls_after_change": brain.calls - calls_before,
    }
    if isinstance(memory, PlumblineMemory):
        memory.rx.close()
    return result


def table(results: list[dict], scenario: dict) -> str:
    right = next((d["text"] for k, d in (scenario.get("replan") or {}).items() if k != "retitle"), None)
    rows = ["| Memory | Answer after the change | Re-checks | Tasks redone | Missed work | Wasted rework | Model calls after the change |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: |"]
    for r in results:
        ok = (right and r["answer"].startswith(right)) or (not right and r["answer"] == r["answer_before"])
        rows.append(f"| {r['memory']} | {'✅' if ok else '❌'} {r['answer'].split('.')[0]} | {r['rechecks']} | "
                    f"{len(r['redone'])} | {len(r['missed'])} | {len(r['wasted'])} | {r['calls_after_change']} |")
    return "\n".join(rows)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--scenario", default=str(DEMO_DIR / "scenario.yaml"))
    ap.add_argument("--all", action="store_true", help="also run the editorial-fix scenario")
    ap.add_argument("--mermaid", action="store_true", help="print the LangGraph graph as Mermaid and exit")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.mermaid:
        scenario = load_scenario(args.scenario)
        print(build_team(PlainMemory(Path("."), scenario), Brain(scenario, Path("."))).get_graph().draw_mermaid())
        return 0
    paths = [Path(args.scenario)]
    if args.all:
        paths.append(DEMO_DIR.parent / "bench" / "scenarios" / "editorial-fix.yaml")
    out = []
    for path in paths:
        scenario = load_scenario(path)
        with tempfile.TemporaryDirectory(prefix="plumbline-langgraph-") as tmp:
            results = [run(cls, scenario, Path(tmp) / cls.__name__)
                       for cls in (PlainMemory, RedoAllMemory, PlumblineMemory)]
        out.append({"scenario": scenario["name"], "results": results})
        if args.json:
            continue
        print(f"\n## {scenario['name']}: {scenario['change']['description']}\n")
        print(f"Question: {QUESTION}\n")
        for r in results:
            print(f"### {r['memory']}")
            print("  after the change: " + " -> ".join(r["log"]))
            print(f"  answer: {r['answer']}\n")
        print(table(results, scenario))
    if args.json:
        print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
