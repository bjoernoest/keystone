from keystone import EvidenceGraph, Policy, blast_radius


def test_relate_native_traversal_matches_python_traversal():
    g = EvidenceGraph()
    for i in range(300):
        g.add_node(f"n{i}", "Function")
    for i in range(299):
        g.add_edge(f"n{i+1}", "CALLS", f"n{i}", observed=True)
    assert g.native_downstream(["n0"], "CALLS") == g.downstream(["n0"], "CALLS")
    assert g.native_downstream(["n150"], "CALLS") == g.downstream(["n150"], "CALLS")


def test_blast_radius_uses_relate_reachable_set():
    g = EvidenceGraph()
    for n, k in [("dep", "PackageVersion"), ("a", "Function"), ("b", "Function"),
                 ("t", "Test"), ("u", "Test")]:
        g.add_node(n, k)
    g.add_edge("a", "CALLS", "dep", observed=True)
    g.add_edge("t", "CALLS", "a", observed=True)
    g.add_edge("b", "CALLS", "u", observed=True)
    br = blast_radius(g, "dep", target_kinds=("Test",))
    assert set(br.reachable) == g.native_downstream(["dep"], "CALLS")
    assert br.targets == ["t"]


def test_native_traversal_handles_multiple_edge_types():
    g = EvidenceGraph()
    for n in ("a", "b", "c"):
        g.add_node(n, "Function")
    g.add_edge("b", "CALLS", "a")
    g.add_edge("c", "USES", "b")
    assert g.native_downstream(["a"], "CALLS|USES") == {"b", "c"}
    assert g.native_downstream(["a"], "CALLS") == {"b"}
