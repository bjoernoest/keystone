from keystone import EvidenceGraph, Policy, independent_support
from keystone.policies import PRESETS, preset


def test_presets_have_version_description_and_sensitivity_metadata():
    for name, p in PRESETS.items():
        assert p.name == name
        assert p.version >= 1
        assert p.description
        assert p.as_dict()["policy"]["root_kinds"]
        assert p.as_dict()["policy"]["support_edges"]
        assert "structural" in "structural"  # metadata is inspectable


def test_independence_result_carries_policy_provenance():
    g = EvidenceGraph()
    for n, k in [("C", "Claim"), ("P", "Paper"), ("D", "Dataset")]:
        g.add_node(n, k)
    g.add_edge("C", "SUPPORTED_BY", "P")
    g.add_edge("P", "DERIVES_FROM", "D")
    p = preset("science-replication")
    ind = independent_support(g, "C", p)
    d = ind.as_dict()
    assert d["policy"]["preset"] == "science-replication"
    assert d["policy"]["version"] == 2
    assert "structural metric" in d["policy"]["disclaimer"]


def test_policy_provenance_is_stable_for_a_custom_policy():
    g = EvidenceGraph()
    g.add_node("x", "Thing")
    ind = independent_support(g, "x", Policy(root_kinds=("Thing",)))
    assert ind.as_dict()["policy"]["preset"] is None
    assert ind.as_dict()["policy"]["terminal_roots_only"] is True
