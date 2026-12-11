"""Load the disclosed science corpus into a Keystone graph."""
import json
from pathlib import Path

from keystone import EvidenceGraph

HERE = Path(__file__).parent


def load() -> EvidenceGraph:
    data = json.loads((HERE / "corpus.json").read_text())
    g = EvidenceGraph()
    for c in data["claims"]:
        g.add_node(c["id"], "Claim", text=c["text"], doi=c["doi"])
    for p in data["papers"]:
        g.add_node(p["id"], "Paper", text=p["text"], doi=p["doi"])
    for d in data["datasets"]:
        g.add_node(d["id"], "Dataset", text=d["text"], doi=d["doi"])
    for s in data["supports"]:
        g.add_edge(s["claim"], "SUPPORTED_BY", s["paper"], evidence=s["paper"])
    for d in data["derives"]:
        g.add_edge(d["paper"], "DERIVES_FROM", d["dataset"], evidence=d["dataset"])
    return g


if __name__ == "__main__":
    print(load().fingerprint())
