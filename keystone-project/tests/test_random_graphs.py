"""Randomized checks of the analytics against independent NetworkX references."""
import random

import networkx as nx

from keystone import EvidenceGraph, Policy, blast_radius, independent_support


def test_blast_radius_matches_networkx_descendants():
    rng = random.Random(11)
    for _ in range(50):
        n = 30
        g = EvidenceGraph()
        for i in range(n):
            g.add_node(f"n{i}", "Test" if i >= 25 else "Function")
        G = nx.DiGraph()
        for i in range(n):
            for j in range(n):
                if i != j and rng.random() < 0.08:
                    g.add_edge(f"n{i}", "CALLS", f"n{j}", observed=True)
                    G.add_edge(f"n{i}", f"n{j}")
        changed = f"n{rng.randrange(n)}"
        # Edges point from dependent to dependency, so dependents are ancestors.
        expected = set(nx.ancestors(G, changed))
        br = blast_radius(g, changed, target_kinds=("Test",))
        kinds = {n["id"]: n["kind"] for n in g.nodes()}
        assert set(br.reachable) == expected
        assert set(br.targets) == {x for x in expected if kinds[x] == "Test"}
        assert set(br.rerun_order) <= expected | {changed}
        if nx.is_directed_acyclic_graph(G):
            assert set(br.rerun_order) == expected | {changed}


def test_independence_matches_node_disjoint_paths_to_roots():
    rng = random.Random(19)
    for _ in range(50):
        g = EvidenceGraph()
        for i in range(12):
            g.add_node(f"n{i}", "Dataset" if i >= 9 else "Function")
        for i in range(9):
            for j in range(i + 1, 12):
                if rng.random() < 0.2:
                    g.add_edge(f"n{i}", "SUPPORTED_BY" if j < 9 else "DERIVES_FROM", f"n{j}", observed=True)
        pol = Policy(root_kinds=("Dataset",), support_edges=("SUPPORTED_BY",),
                     ancestry_edges=("DERIVES_FROM",))
        ind = independent_support(g, "n0", pol)
        # Independent NetworkX reference: node splitting + max flow.
        G = nx.DiGraph()
        for e in g.edges():
            if e["rel"] in ("SUPPORTED_BY", "DERIVES_FROM"):
                G.add_edge(e["src"], e["dst"])
        roots = sorted(n for n in G.nodes if n in {f"n{i}" for i in range(9, 12)})
        H = nx.DiGraph()
        for n in G.nodes:
            cap = 1 if n not in ("n0",) and n not in roots else 10**6
            H.add_edge(f"{n}i", f"{n}o", capacity=cap)
        for u, v in G.edges:
            H.add_edge(f"{u}o", f"{v}i", capacity=10**6)
        for r in roots:
            H.add_edge(f"{r}o", "sink", capacity=1)
        H.add_edge("source", "n0i", capacity=10**6)
        H.add_edge("n0i", "n0o", capacity=10**6)
        expected = nx.maximum_flow(H, "source", "sink", capacity="capacity")[0] if roots else 0
        assert ind.lines == expected
        assert len(ind.paths) == expected
        for path in ind.paths:
            assert path.nodes[0] == "n0"
            assert path.nodes[-1] in roots
            assert len(path.nodes) == len(set(path.nodes))
