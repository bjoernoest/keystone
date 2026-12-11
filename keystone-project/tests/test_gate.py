from keystone import EvidenceGraph, Policy
from keystone.gate import Observer, gate, verify


def test_gate_changes_a_confident_answer_into_research():
    g = EvidenceGraph()
    obs = Observer(g, agent="researcher")
    # The agent drafts a confident claim citing five papers.
    obs.record_claim("claim:shift", "Warming shifts ranges upward")
    g.add_node("dataset:H", "Dataset", ref="herbarium")
    for i in range(1, 6):
        obs.record_source(f"paper:P{i}", f"DOI/P{i}", kind="Paper")
        g.add_edge("claim:shift", "SUPPORTED_BY", f"paper:P{i}", observed=True)
        g.add_edge(f"paper:P{i}", "DERIVES_FROM", "dataset:H")
    obs.record_claim("claim:independent", "Two field studies agree")
    obs.record_source("paper:P6", "DOI/P6", kind="Paper")
    obs.record_source("paper:P7", "DOI/P7", kind="Paper")
    g.add_node("dataset:F6", "Dataset")
    g.add_node("dataset:F7", "Dataset")
    g.add_edge("claim:independent", "SUPPORTED_BY", "paper:P6", observed=True)
    g.add_edge("claim:independent", "SUPPORTED_BY", "paper:P7", observed=True)
    g.add_edge("paper:P6", "DERIVES_FROM", "dataset:F6")
    g.add_edge("paper:P7", "DERIVES_FROM", "dataset:F7")

    verdict = verify(g, "claim:shift", Policy(root_kinds=("Dataset",),
                                               support_edges=("SUPPORTED_BY",),
                                               ancestry_edges=("DERIVES_FROM",)))
    assert verdict.status == "echo"
    assert verdict.support_count == 5 and verdict.independent_lines == 1
    assert "one independent root" in verdict.reason

    result = gate(g, {"claim:shift": "warm", "claim:independent": "ok"},
                  Policy(root_kinds=("Dataset",), support_edges=("SUPPORTED_BY",),
                         ancestry_edges=("DERIVES_FROM",)))
    assert result["route"] == "research"
    assert result["failed"] == ["claim:shift"]
    assert result["verdicts"]["claim:independent"]["status"] == "ok"


def test_gate_fails_soft_when_graph_has_no_roots():
    g = EvidenceGraph()
    g.add_node("c", "Claim")
    g.add_node("s", "Source", ref="notes")
    g.add_edge("c", "SUPPORTED_BY", "s")
    v = verify(g, "c", Policy(root_kinds=("Dataset",)))
    assert v.status == "unverified"
    assert not v.passes


def test_gate_routes_contested_claims_to_research():
    g = EvidenceGraph()
    g.add_node("c", "Claim")
    g.add_node("other", "Claim")
    g.add_edge("other", "CONTRADICTS", "c")
    assert verify(g, "c").status == "contested"
