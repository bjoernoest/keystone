import json
from pathlib import Path

from keystone import EvidenceGraph
from keystone.adapters.base import validate_graph
from keystone.adapters.software import MANIFEST, load_python_functions


def test_software_adapter_conforms(tmp_path):
    (tmp_path / "m.py").write_text("def a():\n    return b()\n\ndef b():\n    return 1\n")
    g = EvidenceGraph()
    load_python_functions(tmp_path / "m.py", g)
    assert MANIFEST.name == "software-python"
    assert MANIFEST.limitations
    assert validate_graph(g, MANIFEST) == []


def test_adapter_manifest_declares_all_emitted_kinds_and_edges(tmp_path):
    (tmp_path / "m.py").write_text("def a():\n    return 1\n")
    g = EvidenceGraph()
    load_python_functions(tmp_path / "m.py", g)
    for n in g.nodes():
        assert n["kind"] in MANIFEST.node_kinds
    for e in g.edges():
        assert e["rel"] in MANIFEST.edge_types
        assert "evidence" in e


def test_adapter_rejects_unknown_edge_types(tmp_path):
    from keystone.adapters.base import AdapterManifest, validate_graph
    g = EvidenceGraph()
    g.add_node("a", "Function")
    g.add_node("b", "Function")
    g.add_edge("a", "MYSTERY", "b", evidence="x")
    manifest = AdapterManifest("x", "1", "x", "1", edge_types=("CALLS",))
    assert any("undeclared edge type" in p for p in validate_graph(g, manifest))
