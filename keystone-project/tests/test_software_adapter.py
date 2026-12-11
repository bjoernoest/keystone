from pathlib import Path

from keystone.adapters.software import load_python_functions
from keystone.analytics import blast_radius
from keystone import EvidenceGraph


def test_adapter_finds_direct_calls_and_blast_radius(tmp_path: Path):
    (tmp_path / "billing.py").write_text(
        "def parse_date(s):\n    return s\n\n"
        "def post_invoice():\n    return helper()\n\n"
        "def helper():\n    return 1\n\n"
        "def invoice_sync():\n    return post_invoice()\n"
    )
    g = EvidenceGraph()
    ids = load_python_functions(tmp_path / "billing.py", g)
    assert set(ids) == {"fn:billing.parse_date", "fn:billing.post_invoice",
                        "fn:billing.helper", "fn:billing.invoice_sync"}
    edges = {(e["src"], e["rel"], e["dst"]) for e in g.edges()}
    assert ("fn:billing.invoice_sync", "CALLS", "fn:billing.post_invoice") in edges
    assert ("fn:billing.post_invoice", "CALLS", "fn:billing.helper") in edges
    br = blast_radius(g, "fn:billing.helper", target_kinds=("EntryPoint", "Test"))
    assert "fn:billing.invoice_sync" in br.reachable
    assert "fn:billing.parse_date" not in br.reachable
