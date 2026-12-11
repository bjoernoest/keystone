from keystone import EvidenceGraph
from keystone.runtime import trace_calls


def test_tracer_records_only_observed_calls(tmp_path):
    (tmp_path / "sample.py").write_text(
        "def helper():\n    return 1\n\n"
        "def caller():\n    return helper()\n\n"
        "def unused():\n    return 2\n"
    )
    import importlib.util
    spec = importlib.util.spec_from_file_location("sample", tmp_path / "sample.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    g = EvidenceGraph()
    with trace_calls(g, root=tmp_path) as tracer:
        module.caller()
    edges = {(e["src"], e["rel"], e["dst"], e["observed"]) for e in g.edges()}
    assert ("fn:sample.caller", "CALLS", "fn:sample.helper", True) in edges
    assert not any(e[2] == "fn:sample.unused" and e[3] for e in edges)
    assert tracer.calls >= 1


def test_unobserved_static_edges_stay_may(tmp_path):
    from keystone import blast_radius
    g = EvidenceGraph()
    g.add_node("dep", "PackageVersion")
    g.add_node("fn:a", "Function")
    g.add_node("test:t", "Test")
    g.add_edge("fn:a", "CALLS", "dep", observed=False)
    g.add_edge("test:t", "CALLS", "fn:a", observed=True)
    may = blast_radius(g, "dep", target_kinds=("Test",), mode="may")
    must = blast_radius(g, "dep", target_kinds=("Test",), mode="must")
    assert may.targets == ["test:t"] and may.may_targets == ["test:t"]
    assert must.targets == []
