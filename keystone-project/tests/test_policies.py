from keystone import EvidenceGraph
from keystone.policies import PRESETS, preset, sensitivity_range


def test_presets_are_versioned_and_named():
    assert set(PRESETS) == {"science-strict", "science-replication", "software-package",
                            "software-runtime", "agent-trace"}
    for p in PRESETS.values():
        assert p.version >= 1 and p.description and p.policy.support_edges
        assert p.as_dict()["name"] == p.name


def test_sensitivity_range_changes_with_shared_method_policy():
    g = EvidenceGraph()
    g.add_node("C", "Claim")
    g.add_node("P1", "Paper")
    g.add_node("P2", "Paper")
    g.add_node("D1", "Dataset")
    g.add_node("D2", "Dataset")
    g.add_node("M", "Method")
    g.add_edge("C", "SUPPORTED_BY", "P1")
    g.add_edge("C", "SUPPORTED_BY", "P2")
    g.add_edge("P1", "USES_DATASET", "D1")
    g.add_edge("P2", "USES_DATASET", "D2")
    g.add_edge("P1", "USES_METHOD", "M")
    g.add_edge("P2", "USES_METHOD", "M")
    strict = preset("science-strict")
    replication = preset("science-replication")
    r = sensitivity_range(g, "C", [strict, replication])
    assert r["min"] == 1 and r["max"] == 2
    assert r["runs"][0]["lines"] != r["runs"][1]["lines"]
    assert "not truth" in r["interpretation"]
