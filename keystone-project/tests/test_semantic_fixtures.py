"""Hand-labelled fixtures for independence semantics.

Random tests prove the algorithms agree with a reference. These fixtures prove the
*meaning* of the metric under a stated policy, including the hard cases.
"""
from keystone import EvidenceGraph, Policy, independent_support, keystones
from keystone.policies import preset


def test_echo_chamber_five_citations_one_root():
    g = EvidenceGraph()
    g.add_node("C", "Claim")
    g.add_node("H", "Dataset")
    for i in range(5):
        g.add_node(f"P{i}", "Paper")
        g.add_edge("C", "SUPPORTED_BY", f"P{i}")
        g.add_edge(f"P{i}", "DERIVES_FROM", "H")
    ind = independent_support(g, "C", preset("science-replication"))
    assert ind.citation_count == 5
    assert ind.lines == 1
    assert ind.roots == ["H"]


def test_shared_method_only_collapses_under_strict_policy():
    g = EvidenceGraph()
    g.add_node("C", "Claim")
    g.add_node("M", "Method")
    for i in range(2):
        g.add_node(f"P{i}", "Paper")
        g.add_node(f"D{i}", "Dataset")
        g.add_edge("C", "SUPPORTED_BY", f"P{i}")
        g.add_edge(f"P{i}", "USES_METHOD", "M")
        g.add_edge(f"P{i}", "USES_DATASET", f"D{i}")
    strict = independent_support(g, "C", preset("science-strict"))
    replication = independent_support(g, "C", preset("science-replication"))
    assert strict.lines == 1 and strict.roots == ["M"]
    assert replication.lines == 2 and set(replication.roots) == {"D0", "D1"}


def test_citation_chain_counts_as_one_root_not_each_step():
    g = EvidenceGraph()
    g.add_node("C", "Claim")
    g.add_node("D", "Dataset")
    previous = None
    for i in range(4):
        p = f"P{i}"
        g.add_node(p, "Paper")
        if previous is None:
            g.add_edge("C", "SUPPORTED_BY", p)
        else:
            g.add_edge(previous, "DERIVES_FROM", p)
        previous = p
    g.add_edge(previous, "DERIVES_FROM", "D")
    ind = independent_support(g, "C", Policy(root_kinds=("Dataset",),
                                              support_edges=("SUPPORTED_BY",),
                                              ancestry_edges=("DERIVES_FROM",)))
    assert ind.lines == 1 and ind.roots == ["D"]


def test_two_disjoint_paths_to_different_roots_are_independent():
    g = EvidenceGraph()
    g.add_node("C", "Claim")
    for name in ("A", "B"):
        g.add_node(f"D{name}", "Dataset")
        g.add_node(f"P{name}", "Paper")
        g.add_edge("C", "SUPPORTED_BY", f"P{name}")
        g.add_edge(f"P{name}", "DERIVES_FROM", f"D{name}")
    ind = independent_support(g, "C", Policy(root_kinds=("Dataset",),
                                              support_edges=("SUPPORTED_BY",),
                                              ancestry_edges=("DERIVES_FROM",)))
    assert ind.lines == 2
    assert {tuple(p.nodes) for p in ind.paths} == {
        ("C", "PA", "DA"), ("C", "PB", "DB")}


def test_shared_intermediate_reduces_independence():
    g = EvidenceGraph()
    for n in ("C", "X", "D1", "D2"):
        g.add_node(n, "Dataset" if n.startswith("D") else "Function")
    g.add_node("P1", "Paper")
    g.add_node("P2", "Paper")
    g.add_edge("C", "SUPPORTED_BY", "P1")
    g.add_edge("C", "SUPPORTED_BY", "P2")
    g.add_edge("P1", "DERIVES_FROM", "X")
    g.add_edge("P2", "DERIVES_FROM", "X")
    g.add_edge("X", "DERIVES_FROM", "D1")
    ind = independent_support(g, "C", Policy(root_kinds=("Dataset",),
                                              support_edges=("SUPPORTED_BY",),
                                              ancestry_edges=("DERIVES_FROM",)))
    assert ind.lines == 1
    assert ind.roots == ["D1"]


def test_keystone_is_shared_method_not_shared_dataset_under_strict_policy():
    g = EvidenceGraph()
    for i in range(3):
        g.add_node(f"C{i}", "Claim")
        g.add_node(f"P{i}", "Paper")
        g.add_node(f"D{i}", "Dataset")
        g.add_edge(f"C{i}", "SUPPORTED_BY", f"P{i}")
        g.add_edge(f"P{i}", "DERIVES_FROM", f"D{i}")
    g.add_node("M", "Method")
    g.add_edge("C0", "USES_METHOD", "M")
    g.add_edge("C1", "USES_METHOD", "M")
    g.add_edge("C2", "USES_METHOD", "M")
    ranked = keystones(g, targets=["C0", "C1", "C2"],
                       policy=preset("science-strict"))
    assert ranked[0].node == "M"
    assert ranked[0].targets_affected == 3
