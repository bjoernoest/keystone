"""Build the real sample-package graph and compute its blast radius."""
from pathlib import Path

from keystone import Policy, blast_radius
from keystone.adapters.software import add_test, load_python_functions
from keystone import EvidenceGraph

HERE = Path(__file__).parent / "sample_package"


def build() -> EvidenceGraph:
    g = EvidenceGraph()
    g.add_node("pkg:httpcore", "PackageVersion", name="httpcore")
    g.add_node("pkg:httpx", "PackageVersion", name="httpx")
    load_python_functions(HERE / "billing.py", g)
    # The package's HTTP call is represented as a dependency on httpx/httpcore.
    g.add_edge("fn:billing._http_request", "DEPENDS_ON", "pkg:httpx", observed=False,
               evidence="billing.py HTTP client")
    g.add_edge("fn:billing._http_request", "USES", "pkg:httpcore", observed=False,
               evidence="billing.py HTTP client")
    g.add_edge("fn:billing._http_request", "DEPENDS_ON", "pkg:httpcore", observed=False,
               evidence="billing.py HTTP client")
    add_test(g, "sync", "test_sync_invoices", ["fn:billing.sync_invoices"],
             ["fn:billing.sync_invoices"])
    add_test(g, "export", "test_export_date", ["fn:billing.nightly_export"],
             ["fn:billing.nightly_export"])
    return g


def result() -> dict:
    g = build()
    br = blast_radius(g, "pkg:httpcore", target_kinds=("Test", "EntryPoint"))
    return {"graph": g, "blast": br}


if __name__ == "__main__":
    r = result()
    print(r["blast"].as_dict())
