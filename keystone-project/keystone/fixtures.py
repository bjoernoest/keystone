"""Hand-built graphs with known answers. The expected numbers are the specification."""
from .graph import EvidenceGraph


def science_echo() -> EvidenceGraph:
    """Five papers support C2; four reuse dataset H from P1.

    P1..P5 all SUPPORTS C2. P2..P5 DERIVES_FROM H. P1 DERIVES_FROM H too.
    P6 and P7 are independent field studies supporting C2.
    Correct independent lines: H, P6, P7 -> 3 (if P1 is also rooted in H).
    """
    g = EvidenceGraph()
    g.add_node("C2", "Claim", text="Warming shifts ranges upward")
    for i in range(1, 8):
        g.add_node(f"P{i}", "Paper", text=f"Paper {i}")
        g.add_edge("C2", "SUPPORTED_BY", f"P{i}", evidence=f"abstract P{i}")
    g.add_node("H", "Dataset", text="Herbarium sheets 1900-1950")
    for i in range(1, 6):
        g.add_edge(f"P{i}", "DERIVES_FROM", "H")
    # P6 and P7 are independent field-transect studies.
    g.add_node("F6", "Dataset", text="Field transects A")
    g.add_node("F7", "Dataset", text="Field transects B")
    g.add_edge("P6", "DERIVES_FROM", "F6")
    g.add_edge("P7", "DERIVES_FROM", "F7")
    return g


def software_blast() -> EvidenceGraph:
    """httpcore change reaches two entry points/tests; parse_date is unaffected."""
    g = EvidenceGraph()
    g.add_node("pkg:httpcore", "PackageVersion", name="httpcore")
    g.add_node("pkg:httpx", "PackageVersion", name="httpx")
    g.add_node("fn:httpx.request", "Function", name="httpx.request")
    g.add_node("fn:post_invoice", "Function", name="post_invoice")
    g.add_node("fn:invoice_sync", "EntryPoint", name="invoice_sync")
    g.add_node("fn:parse_date", "Function", name="parse_date")
    g.add_node("fn:validate", "Function", name="validate_invoice")
    g.add_node("test:invoice", "Test", name="test_invoice_sync")
    g.add_node("test:date", "Test", name="test_parse_date")
    g.add_edge("fn:httpx.request", "DEPENDS_ON", "pkg:httpcore", observed=True)
    g.add_edge("fn:httpx.request", "USES", "pkg:httpcore", observed=True)
    g.add_edge("fn:httpx.request", "USES", "pkg:httpx", observed=True)
    g.add_edge("fn:post_invoice", "CALLS", "fn:httpx.request", observed=True)
    g.add_edge("fn:invoice_sync", "CALLS", "fn:post_invoice", observed=True)
    g.add_edge("test:invoice", "CALLS", "fn:invoice_sync", observed=True)
    g.add_edge("test:invoice", "TESTS", "fn:invoice_sync", observed=True)
    g.add_edge("fn:validate", "CALLS", "fn:parse_date", observed=True)
    g.add_edge("test:date", "CALLS", "fn:parse_date", observed=True)
    g.add_edge("test:date", "TESTS", "fn:parse_date", observed=True)
    return g


def keystone_fixture() -> EvidenceGraph:
    """Method M supports claims through four papers; P9 is M's retracted origin."""
    g = EvidenceGraph()
    for i in range(1, 4):
        g.add_node(f"C{i}", "Claim", text=f"Claim {i}")
    g.add_node("P9", "Paper", text="Original method paper")
    g.add_node("M", "Method", text="Thinning method")
    g.add_edge("M", "DERIVES_FROM", "P9")
    for i in range(1, 4):
        g.add_node(f"F{i}", "Paper", text=f"Figure {i}")
        g.add_edge(f"F{i}", "USES", "M")
        g.add_edge(f"C{i}", "SUPPORTED_BY", f"F{i}")
    return g
