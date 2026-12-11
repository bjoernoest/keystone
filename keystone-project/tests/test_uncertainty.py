from pathlib import Path

from keystone import EvidenceGraph, Policy, blast_radius, independent_support
from keystone.adapters.software import load_python_functions


def test_dynamic_calls_are_explicit_unknown_nodes(tmp_path: Path):
    (tmp_path / "dyn.py").write_text(
        "def invoke(name):\n    return getattr(registry, name)()\n\n"
        "def registry():\n    return 1\n"
    )
    g = EvidenceGraph()
    load_python_functions(tmp_path / "dyn.py", g)
    unknown = [n for n in g.nodes("Unknown")]
    assert unknown
    assert any("getattr" in u["unresolved"][0] for u in unknown)
    # The unknown callee belongs to invoke, not to registry, so it is not
    # downstream of registry. It must be reported when invoke is reachable.
    br = blast_radius(g, "fn:dyn.registry", target_kinds=("Test", "EntryPoint", "Unknown"))
    assert br.unresolved == []
    br = blast_radius(g, "fn:dyn.invoke", target_kinds=("Test", "EntryPoint", "Unknown"))
    assert br.unresolved
    assert br.unknown_dynamic is True


def test_unresolved_calls_are_not_treated_as_resolved_paths():
    g = EvidenceGraph()
    g.add_node("dep", "PackageVersion")
    g.add_node("fn:a", "Function")
    g.add_node("test:t", "Test")
    g.add_node("unknown:x", "Unknown", unresolved=["line 1: dynamic"])
    g.add_edge("fn:a", "CALLS", "dep", observed=False)
    g.add_edge("test:t", "CALLS", "fn:a", observed=True)
    g.add_edge("fn:a", "UNKNOWN_CALL", "unknown:x", observed=False)
    br = blast_radius(g, "dep", target_kinds=("Test",))
    assert br.unknown_dynamic is True
    assert br.unresolved[0]["node"] == "unknown:x"
    assert br.may_targets == ["test:t"]
    assert br.must_targets == []


def test_must_mode_ignores_static_only_paths():
    g = EvidenceGraph()
    g.add_node("dep", "PackageVersion")
    g.add_node("fn:a", "Function")
    g.add_node("test:t", "Test")
    g.add_edge("fn:a", "CALLS", "dep", observed=False)
    g.add_edge("test:t", "CALLS", "fn:a", observed=True)
    must = blast_radius(g, "dep", target_kinds=("Test",), mode="must")
    may = blast_radius(g, "dep", target_kinds=("Test",), mode="may")
    assert must.targets == []
    assert may.targets == ["test:t"]


def test_policy_terminal_roots_are_explicit():
    g = EvidenceGraph()
    for n, k in [("C", "Claim"), ("P", "Paper"), ("D", "Dataset")]:
        g.add_node(n, k)
    g.add_edge("C", "SUPPORTED_BY", "P")
    g.add_edge("P", "DERIVES_FROM", "D")
    terminal = independent_support(g, "C", Policy(root_kinds=("Paper", "Dataset"),
                                                  support_edges=("SUPPORTED_BY",),
                                                  ancestry_edges=("DERIVES_FROM",),
                                                  terminal_roots_only=True))
    all_roots = independent_support(g, "C", Policy(root_kinds=("Paper", "Dataset"),
                                                   support_edges=("SUPPORTED_BY",),
                                                   ancestry_edges=("DERIVES_FROM",),
                                                   terminal_roots_only=False))
    assert terminal.lines == 1 and terminal.roots == ["D"]
    assert all_roots.lines == 2 and set(all_roots.roots) == {"P", "D"}
