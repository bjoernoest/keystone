"""Benchmark: what happens to finished work when the world changes.

Three strategies on the same graph, after all tasks are done and one source changes:

- redo-nothing:    a plain memory agent; outdated work stays done.
- redo-everything: rerun every task after any change.
- plumbline:          re-check stale beliefs (root cause first), reopen only contradicted dependents.

Ground truth (``truly_affected``) is hand-labelled in each scenario file before
any strategy runs. Synthetic graphs use the dependency closure computed
independently with networkx as ground truth.
"""
from __future__ import annotations

import random
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .paths import repo_dir
from .demo import compare, load_scenario, run_scenario

BENCH_DIR = repo_dir("bench")
SCENARIOS = ["license-change", "price-change", "dropped-feature", "editorial-fix", "unused-source",
             "research-thermal", "software-framework"]


@dataclass
class Score:
    strategy: str
    redone: set
    truth: set
    re_checks: int

    @property
    def missed(self) -> int:
        return len(self.truth - self.redone)

    @property
    def wasted(self) -> int:
        return len(self.redone - self.truth)

    @property
    def precision(self) -> float | None:
        return len(self.redone & self.truth) / len(self.redone) if self.redone else None

    @property
    def recall(self) -> float | None:
        return len(self.redone & self.truth) / len(self.truth) if self.truth else None


def _fmt(x: float | None) -> str:
    return "–" if x is None else f"{x:.2f}"


def score_scenario(path: Path, workdir: Path) -> tuple[dict, list[Score], list[str]]:
    sc = load_scenario(path)
    truth = set(sc["truly_affected"])
    tasks = set(sc["tasks"])
    result = run_scenario(path, workdir, say=lambda _: None)
    diffs = compare(result, sc.get("expected", {}))
    scores = [
        Score("redo-nothing", set(), truth, 0),
        Score("redo-everything", tasks, truth, 0),
        Score("plumbline", set(result["reopened"]), truth, result["re_checks"]),
    ]
    return sc, scores, diffs


def synthetic(n_graphs: int = 50, seed: int = 7) -> list[Score]:
    """Random dependency graphs; ground truth = networkx ancestors of the contradicted assumption."""
    import networkx as nx

    from .core import Plumbline

    rng = random.Random(seed)
    totals = {"redo-nothing": [set(), set(), 0], "redo-everything": [set(), set(), 0], "plumbline": [set(), set(), 0]}
    for g in range(n_graphs):
        rx = Plumbline(":memory:")
        G = nx.DiGraph()
        a_ids = [rx.assume(f"a{i}") for i in range(rng.randint(2, 6))]
        d_ids: list[str] = []
        for i in range(rng.randint(3, 12)):
            pool = a_ids + d_ids
            ups = rng.sample(pool, k=min(len(pool), rng.randint(1, 2)))
            d_ids.append(rx.decide(f"d{i}", ups))
            G.add_edges_from((d_ids[-1], u) for u in ups)
        t_ids: list[str] = []
        for i in range(rng.randint(5, 20)):
            impl = rng.choice(d_ids)
            deps = rng.sample(t_ids, k=min(len(t_ids), rng.randint(0, 2))) if t_ids else []
            t = rx.add_task(f"t{i}", impl, deps)
            t_ids.append(t)
            G.add_edge(t, impl)
            G.add_edges_from((t, d) for d in deps)
        rx.store.q("MATCH (t:Task) SET t.status = 'done'")
        target = rng.choice(a_ids)
        G.add_nodes_from(a_ids)
        truth = {f"{g}:{t}" for t in nx.ancestors(G, target) if t in t_ids}
        res = rx.verify(target, False)
        everything = {f"{g}:{t}" for t in t_ids}
        for name, redone in (("redo-nothing", set()), ("redo-everything", everything),
                             ("plumbline", {f"{g}:{t}" for t in res["reopened"]})):
            totals[name][0] |= redone
            totals[name][1] |= truth
        totals["plumbline"][2] += 1
        rx.close()
    return [Score(k, v[0], v[1], v[2]) for k, v in totals.items()]


def table(rows: list[tuple[str, Score]]) -> list[str]:
    out = ["| Scenario | Strategy | Tasks redone | Missed work | Wasted rework | Precision | Recall | Re-checks |",
           "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for name, s in rows:
        strategy = f"**{s.strategy}**" if s.strategy == "plumbline" else s.strategy
        out.append(f"| {name} | {strategy} | {len(s.redone)} | {s.missed} | {s.wasted} | "
                   f"{_fmt(s.precision)} | {_fmt(s.recall)} | {s.re_checks} |")
    return out


def run(n_graphs: int = 50, write: bool = True, say=print) -> int:
    rows: list[tuple[str, Score]] = []
    failures = []
    with tempfile.TemporaryDirectory(prefix="plumbline-bench-") as tmp:
        for name in SCENARIOS:
            sc, scores, diffs = score_scenario(BENCH_DIR / "scenarios" / f"{name}.yaml", Path(tmp) / name)
            if diffs:
                failures.append((name, diffs))
            rows += [(name, s) for s in scores]
    syn = synthetic(n_graphs)
    lines = [
        "# Benchmark results",
        "",
        "Generated by `plumbline bench`. All tasks are done when one source changes; each strategy decides what "
        "to redo. Ground truth (`truly_affected`) is hand-labelled in `bench/scenarios/*.yaml` before any "
        "strategy runs. Re-checks are verification steps (each one LLM turn in a live run).",
        "",
        *table(rows),
        "",
        f"## Synthetic graphs ({n_graphs} random dependency graphs, one contradicted assumption each)",
        "",
        "Ground truth: tasks that transitively depend on the contradicted assumption, computed independently "
        "with networkx. Counts are summed over all graphs.",
        "",
        *table([("synthetic", s) for s in syn]),
        "",
        "## Limits",
        "",
        "- Plumbline can only reopen work whose dependency was recorded. In `price-change` it finds the affected "
        "tasks because the Analyst recorded a budget assumption; without that link the change would only "
        "mark the pricing fact stale. Recording assumptions with their supporting facts is the agent's job.",
        "- The synthetic rows check the propagation engine against an independent implementation on random "
        "shapes; by construction they cannot show missing links.",
        "- Re-checks are counted as verification steps here. Their real cost (LLM calls) comes from live agent "
        "runs (`plumbline demo --agents llm`).",
        "",
    ]
    text = "\n".join(lines)
    say(text)
    if write:
        (BENCH_DIR / "results.md").write_text(text)
        say(f"Wrote {BENCH_DIR / 'results.md'}")
    if failures:
        for name, diffs in failures:
            say(f"Scenario {name} does not match its expected result:")
            for d in diffs:
                say(f"  {d}")
        return 1
    return 0
