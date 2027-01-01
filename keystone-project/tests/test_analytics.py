from keystone import EvidenceGraph, Policy, blast_radius, independent_support, keystones
from keystone.fixtures import keystone_fixture, science_echo, software_blast


def test_echo_chamber_counts_roots_not_citations():
    g = science_echo()
    ind = independent_support(g, "C2", Policy(root_kinds=("Dataset",), support_edges=("SUPPORTED_BY",),
                                              ancestry_edges=("DERIVES_FROM",)))
    assert ind.citation_count == 7
    assert ind.lines == 3                                   # H (shared), F6, F7
    roots = {p.nodes[-1] for p in ind.paths}
    assert roots == {"H", "F6", "F7"}


def test_removing_the_shared_root_removes_echoed_support():
    g = science_echo()
    ind = independent_support(g, "C2", Policy(root_kinds=("Dataset",), support_edges=("SUPPORTED_BY",),
                                              ancestry_edges=("DERIVES_FROM",)), exclude="H")
    assert ind.lines == 2                                   # only F6 and F7 remain


def test_keystone_ranks_shared_method_first():
    g = keystone_fixture()
    ranked = keystones(g, targets=["C1", "C2", "C3"],
                       policy=Policy(root_kinds=("Paper",), support_edges=("SUPPORTED_BY", "USES"),
                                     ancestry_edges=("DERIVES_FROM",)))
    assert ranked[0].node == "M"
    assert ranked[0].targets_affected == 3
    assert ranked[0].support_lost == 3


def test_blast_radius_reaches_only_the_paths_that_exist():
    g = software_blast()
    br = blast_radius(g, "pkg:httpcore", target_kinds=("EntryPoint", "Test"))
    assert set(br.targets) == {"fn:invoice_sync", "test:invoice"}
    assert "fn:parse_date" not in br.reachable
    assert br.paths["test:invoice"].nodes[0] == "pkg:httpcore"
    assert br.paths["test:invoice"].nodes[-1] == "test:invoice"
    assert br.rerun_order.index("pkg:httpcore") < br.rerun_order.index("fn:httpx.request") < \
        br.rerun_order.index("fn:post_invoice") < br.rerun_order.index("fn:invoice_sync")


def test_observed_only_filters_static_edges():
    g = software_blast()
    br = blast_radius(g, "pkg:httpcore", target_kinds=("EntryPoint", "Test"),
                      policy=Policy(observed_only=True))
    assert "fn:invoice_sync" in br.targets                          # all observed
    assert not any(not e.get("observed") for e in g.edges()
                   if e["src"] in br.reachable)


def test_confidence_is_multiplied_along_the_path():
    g = EvidenceGraph()
    g.add_node("a", "Claim")
    g.add_node("b", "Function")
    g.add_node("c", "Function")
    g.add_node("t", "Test")
    g.add_edge("b", "CALLS", "a", confidence=0.5)
    g.add_edge("c", "CALLS", "b", confidence=0.5)
    g.add_edge("t", "CALLS", "c", confidence=1.0)
    br = blast_radius(g, "a", target_kinds=("Test",))
    assert abs(br.paths["t"].confidence - 0.25) < 1e-9


def test_self_links_and_unknown_ids_are_rejected():
    g = EvidenceGraph()
    g.add_node("a", "Node")
    try:
        g.add_edge("a", "CALLS", "a")
    except Exception as e:
        assert "itself" in str(e)
    else:
        raise AssertionError("self link must be rejected")
    try:
        g.add_edge("a", "CALLS", "missing")
    except Exception as e:
        assert "cannot link" in str(e)
    else:
        raise AssertionError("unknown id must be rejected")


def test_keystones_cache_respects_limit():
    g = EvidenceGraph()
    for i in range(6):
        g.add_node(f"C{i}", "Claim")
        g.add_node(f"D{i}", "Dataset")
        g.add_edge(f"C{i}", "SUPPORTED_BY", f"D{i}")
    assert len(keystones(g, limit=3)) == 3
    assert len(keystones(g, limit=10)) == 6
    keystones(g, limit=10).clear()                                  # callers cannot damage the cache
    assert len(keystones(g, limit=10)) == 6
    assert keystones(g, candidates=[]) == []
