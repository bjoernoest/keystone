"""Random dependency graphs checked against networkx as an independent reference (FR-C3, NFR-2)."""
import os

import networkx as nx
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from plumbline import Plumbline
from tests.conftest import FakeClock

EXAMPLES = int(os.environ.get("PLUMBLINE_RANDOM_EXAMPLES", "100"))


@st.composite
def graphs(draw):
    n_a = draw(st.integers(1, 4))
    n_d = draw(st.integers(1, 8))
    n_t = draw(st.integers(1, 10))
    decisions = []
    for i in range(n_d):
        pool = [("a", j) for j in range(n_a)] + [("d", j) for j in range(i)]
        ups = draw(st.lists(st.sampled_from(pool), min_size=1, max_size=3, unique=True))
        decisions.append(ups)
    tasks = []
    for i in range(n_t):
        impl = draw(st.integers(0, n_d - 1))
        deps = draw(st.lists(st.integers(0, i - 1), max_size=2, unique=True)) if i else []
        status = draw(st.sampled_from(["open", "done", "claimed"]))
        tasks.append((impl, deps, status))
    target = draw(st.integers(0, n_a - 1))
    return n_a, decisions, tasks, target


@settings(max_examples=EXAMPLES, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(graphs())
def test_contradiction_matches_networkx_ancestors(spec):
    n_a, decisions, tasks, target = spec
    rx = Plumbline(":memory:", clock=FakeClock())
    G = nx.DiGraph()
    a_ids = [rx.assume(f"a{i}") for i in range(n_a)]
    d_ids = []
    for i, ups in enumerate(decisions):
        refs = [a_ids[j] if k == "a" else d_ids[j] for k, j in ups]
        d_ids.append(rx.decide(f"d{i}", refs))
        G.add_edges_from((d_ids[-1], r) for r in refs)
    t_ids = []
    for i, (impl, deps, status) in enumerate(tasks):
        t = rx.add_task(f"t{i}", d_ids[impl], depends_on=[t_ids[j] for j in deps])
        t_ids.append(t)
        G.add_edge(t, d_ids[impl])
        G.add_edges_from((t, t_ids[j]) for j in deps)
        rx.store.q("MATCH (n:Task {id: $id}) SET n.status = $s", id=t, s=status)
    G.add_nodes_from(a_ids)

    target_id = a_ids[target]
    before = {t: s for t, (_, _, s) in zip(t_ids, tasks)}
    res = rx.verify(target_id, False)

    affected = nx.ancestors(G, target_id)
    assert set(rx.dependents([target_id])) == affected
    assert set(res["invalidated"]) == {d for d in d_ids if d in affected}
    assert set(res["reopened"]) == {t for t in t_ids if t in affected and before[t] in ("done", "claimed")}
    for t in t_ids:
        expected = "reopened" if t in res["reopened"] else before[t]
        assert rx.get(t)["status"] == expected
    for d in d_ids:
        assert rx.get(d)["status"] == ("invalid" if d in affected else "valid")

    fp = rx.store.fingerprint()
    rx.verify(target_id, False)          # same change again: no-op
    assert rx.store.fingerprint() == fp
    rx.close()
