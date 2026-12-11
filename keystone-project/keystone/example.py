"""A populated example store: a small research question and the code that analyses it.

Research: do neonicotinoids drive wild-bee decline? Nine papers look like plenty of support,
but most of them reuse one survey dataset or one statistical method.

Software: the pipeline that produces those numbers, with observed edges (seen at runtime),
statically inferred edges, and one call Keystone could not resolve.

``keystone seed`` writes this into a store so every CLI command has data to work on.
"""
from __future__ import annotations

from . import EvidenceGraph

CLAIMS = [
    ("C1", "Neonicotinoid exposure reduces wild-bee abundance in farmland"),
    ("C2", "Field-realistic doses impair bee foraging"),
    ("C3", "The EU 2018 restrictions were followed by recovery"),
]

PAPERS = [
    ("P1", "UK survey trend analysis"),
    ("P2", "Regional re-analysis of the UK survey"),
    ("P3", "Meta-analysis of survey-based studies"),
    ("P4", "Swedish field transects 2019"),
    ("P5", "Lab dosing trial"),
    ("P6", "Replication of the dosing trial"),
    ("P7", "Semi-field cage study"),
    ("P8", "Post-ban monitoring"),
    ("P9", "Pesticide sales vs. decline"),
    ("P10", "Occupancy modelling (2012)"),
    ("P11", "Foraging assay protocol (2010)"),
]

DATASETS = [
    ("D_survey", "UK national bee survey 1995-2015"),
    ("D_swe", "Swedish field transects 2019"),
    ("D_lab", "Lab dosing measurements, lab A"),
    ("D_lab2", "Lab dosing measurements, lab B"),
    ("D_cage", "Semi-field cage counts"),
    ("D_sales", "National pesticide sales records"),
]

METHODS = [
    ("M_occ", "Occupancy model v2"),
    ("M_assay", "Foraging assay protocol"),
]

# claim -> papers that support it
SUPPORT = {
    "C1": ["P1", "P2", "P3", "P4", "P8"],
    "C2": ["P5", "P6", "P7"],
    "C3": ["P3", "P8", "P9"],
}

# paper -> datasets it derives from
PAPER_DATA = {
    "P1": ["D_survey"], "P2": ["D_survey"], "P3": ["D_survey"], "P8": ["D_survey"],
    "P4": ["D_swe"], "P5": ["D_lab"], "P6": ["D_lab2"], "P7": ["D_cage"], "P9": ["D_sales"],
}

# paper -> methods it uses
PAPER_METHOD = {
    "P1": ["M_occ"], "P2": ["M_occ"], "P4": ["M_occ"], "P8": ["M_occ"],
    "P5": ["M_assay"], "P6": ["M_assay"], "P7": ["M_assay"],
}

METHOD_ORIGIN = {"M_occ": "P10", "M_assay": "P11"}

PACKAGES = [("pkg:pandas", "pandas 2.2"), ("pkg:statsmodels", "statsmodels 0.14"),
            ("pkg:numpy", "numpy 1.26"), ("pkg:matplotlib", "matplotlib 3.8")]

FUNCTIONS = [("fn:load_survey", "load_survey"), ("fn:fit_occupancy", "fit_occupancy"),
             ("fn:dose_response", "dose_response"), ("fn:plot_trends", "plot_trends")]

ENTRYPOINTS = [("ep:run_analysis", "run_analysis"), ("ep:make_report", "make_report")]

TESTS = [("test:load", "test_load_survey"), ("test:occupancy", "test_fit_occupancy"),
         ("test:dose", "test_dose_response"), ("test:report", "test_make_report")]

# (src, rel, dst, observed, evidence)
CODE_EDGES = [
    ("fn:load_survey", "DEPENDS_ON", "pkg:pandas", True, "import pandas"),
    ("fn:fit_occupancy", "DEPENDS_ON", "pkg:statsmodels", True, "import statsmodels"),
    ("fn:fit_occupancy", "CALLS", "fn:load_survey", True, "runtime trace"),
    ("fn:dose_response", "DEPENDS_ON", "pkg:numpy", True, "import numpy"),
    ("fn:plot_trends", "DEPENDS_ON", "pkg:matplotlib", True, "import matplotlib"),
    ("fn:plot_trends", "CALLS", "fn:fit_occupancy", False, "static call in plot_trends"),
    ("ep:run_analysis", "CALLS", "fn:fit_occupancy", True, "runtime trace"),
    ("ep:run_analysis", "CALLS", "fn:dose_response", True, "runtime trace"),
    ("ep:make_report", "CALLS", "fn:plot_trends", False, "static call in make_report"),
    ("test:load", "CALLS", "fn:load_survey", True, "pytest trace"),
    ("test:occupancy", "CALLS", "fn:fit_occupancy", True, "pytest trace"),
    ("test:dose", "CALLS", "fn:dose_response", True, "pytest trace"),
    ("test:report", "CALLS", "ep:make_report", True, "pytest trace"),
]


def build(path: str = ":memory:") -> EvidenceGraph:
    g = EvidenceGraph(path)
    for cid, text in CLAIMS:
        g.add_node(cid, "Claim", text=text)
    for pid, text in PAPERS:
        g.add_node(pid, "Paper", text=text)
    for did, text in DATASETS:
        g.add_node(did, "Dataset", text=text)
    for mid, text in METHODS:
        g.add_node(mid, "Method", text=text)
    for claim, papers in SUPPORT.items():
        for p in papers:
            g.add_edge(claim, "SUPPORTED_BY", p, evidence=f"{p} abstract")
    for p, datasets in PAPER_DATA.items():
        for d in datasets:
            g.add_edge(p, "DERIVES_FROM", d, evidence=f"{p} data section")
    for p, methods in PAPER_METHOD.items():
        for m in methods:
            g.add_edge(p, "USES", m, evidence=f"{p} methods section")
    for m, origin in METHOD_ORIGIN.items():
        g.add_edge(m, "DERIVES_FROM", origin, evidence="original method paper")

    for nid, name in PACKAGES:
        g.add_node(nid, "PackageVersion", name=name)
    for nid, name in FUNCTIONS:
        g.add_node(nid, "Function", name=name)
    for nid, name in ENTRYPOINTS:
        g.add_node(nid, "EntryPoint", name=name)
    for nid, name in TESTS:
        g.add_node(nid, "Test", name=name)
    g.add_node("unk:plugin", "Unknown", name="plot plugin (dynamic dispatch)",
               unresolved="getattr(plugin, name)()")
    for src, rel, dst, observed, evidence in CODE_EDGES:
        g.add_edge(src, rel, dst, observed=observed, evidence=evidence)
        if src.startswith("test:"):
            g.add_edge(src, "TESTS", dst, observed=observed, evidence=evidence)
    g.add_edge("fn:plot_trends", "UNKNOWN_CALL", "unk:plugin", observed=False,
               evidence="dynamic dispatch in plot_trends")
    return g


# ---------------------------------------------------------------- blast-radius example
# An orders service: which entry points and tests must rerun when a dependency changes?
BLAST_PACKAGES = [
    ("pkg:httpcore", "httpcore 1.0"), ("pkg:httpx", "httpx 0.27"), ("pkg:stripe", "stripe 9.0"),
    ("pkg:pydantic", "pydantic 2.7"), ("pkg:sqlalchemy", "sqlalchemy 2.0"),
    ("pkg:redis", "redis 5.0"), ("pkg:jinja2", "jinja2 3.1"), ("pkg:dateutil", "python-dateutil 2.9"),
]

BLAST_FUNCTIONS = [
    ("fn:http_request", "http_client.request"), ("fn:charge", "payments.charge"),
    ("fn:refund", "payments.refund"), ("fn:create_order", "orders.create_order"),
    ("fn:cancel_order", "orders.cancel_order"), ("fn:list_orders", "orders.list_orders"),
    ("fn:db_save", "db.save"), ("fn:db_load", "db.load"), ("fn:cache_get", "cache.get"),
    ("fn:cache_drop", "cache.invalidate"), ("fn:render_invoice", "reports.render_invoice"),
    ("fn:parse_date", "utils.parse_date"), ("fn:send_email", "notify.send_email"),
]

BLAST_ENTRYPOINTS = [
    ("ep:post_orders", "POST /orders"), ("ep:delete_orders", "DELETE /orders/{id}"),
    ("ep:get_orders", "GET /orders"), ("ep:nightly_invoices", "job: nightly_invoices"),
    ("ep:notify_job", "job: notify_customers"),
]

BLAST_TESTS = [
    ("test:create", "test_create_order"), ("test:cancel", "test_cancel_order"),
    ("test:list", "test_list_orders"), ("test:invoice", "test_nightly_invoices"),
    ("test:email", "test_send_email"), ("test:date", "test_parse_date"),
    ("test:cache", "test_cache_roundtrip"),
]

# (src, rel, dst, observed): observed edges were seen at runtime, the rest are static.
BLAST_EDGES = [
    ("pkg:httpx", "DEPENDS_ON", "pkg:httpcore", True),
    ("fn:http_request", "DEPENDS_ON", "pkg:httpx", True),
    ("fn:charge", "CALLS", "fn:http_request", True),
    ("fn:charge", "DEPENDS_ON", "pkg:stripe", True),
    ("fn:refund", "DEPENDS_ON", "pkg:stripe", True),
    ("fn:refund", "CALLS", "fn:http_request", False),
    ("fn:create_order", "DEPENDS_ON", "pkg:pydantic", True),
    ("fn:create_order", "CALLS", "fn:charge", True),
    ("fn:create_order", "CALLS", "fn:db_save", True),
    ("fn:create_order", "CALLS", "fn:cache_drop", True),
    ("fn:cancel_order", "CALLS", "fn:refund", True),
    ("fn:cancel_order", "CALLS", "fn:db_save", True),
    ("fn:list_orders", "CALLS", "fn:db_load", True),
    ("fn:list_orders", "CALLS", "fn:cache_get", True),
    ("fn:list_orders", "CALLS", "fn:parse_date", True),
    ("fn:db_save", "DEPENDS_ON", "pkg:sqlalchemy", True),
    ("fn:db_load", "DEPENDS_ON", "pkg:sqlalchemy", True),
    ("fn:cache_get", "DEPENDS_ON", "pkg:redis", True),
    ("fn:cache_drop", "DEPENDS_ON", "pkg:redis", True),
    ("fn:render_invoice", "DEPENDS_ON", "pkg:jinja2", True),
    ("fn:render_invoice", "CALLS", "fn:db_load", True),
    ("fn:parse_date", "DEPENDS_ON", "pkg:dateutil", True),
    ("fn:send_email", "DEPENDS_ON", "pkg:jinja2", True),
    ("fn:send_email", "CALLS", "fn:http_request", False),
    ("ep:post_orders", "CALLS", "fn:create_order", True),
    ("ep:delete_orders", "CALLS", "fn:cancel_order", True),
    ("ep:get_orders", "CALLS", "fn:list_orders", True),
    ("ep:nightly_invoices", "CALLS", "fn:render_invoice", True),
    ("ep:notify_job", "CALLS", "fn:send_email", False),
    ("test:create", "CALLS", "ep:post_orders", True),
    ("test:cancel", "CALLS", "ep:delete_orders", True),
    ("test:list", "CALLS", "ep:get_orders", True),
    ("test:invoice", "CALLS", "ep:nightly_invoices", True),
    ("test:email", "CALLS", "ep:notify_job", True),
    ("test:date", "CALLS", "fn:parse_date", True),
    ("test:cache", "CALLS", "fn:cache_get", True),
]


def build_blast(path: str = ":memory:") -> EvidenceGraph:
    g = EvidenceGraph(path)
    for nodes, kind in ((BLAST_PACKAGES, "PackageVersion"), (BLAST_FUNCTIONS, "Function"),
                        (BLAST_ENTRYPOINTS, "EntryPoint"), (BLAST_TESTS, "Test")):
        for nid, name in nodes:
            g.add_node(nid, kind, name=name)
    g.add_node("unk:template_hook", "Unknown", name="template hook (dynamic dispatch)",
               unresolved="getattr(hooks, name)()")
    for src, rel, dst, observed in BLAST_EDGES:
        g.add_edge(src, rel, dst, observed=observed,
                   evidence="runtime trace" if observed else "static analysis")
    g.add_edge("fn:send_email", "UNKNOWN_CALL", "unk:template_hook", observed=False,
               evidence="dynamic dispatch in send_email")
    return g


def build_plumbline(path: str, root: str) -> dict:
    """A Plumbline store for a vendor review, with one belief resting on echoing sources.

    Needs ``plumbline`` installed. Returns the node ids by name so callers can change a
    source and re-check. URL sources are hashed from their address, so nothing touches the network.
    """
    from pathlib import Path
    import plumbline.sources as sources
    from plumbline import Plumbline, file, url, user

    Path(root, "brief.md").write_text("We must keep the data in our own cluster.")
    Path(root, "legal.md").write_text("Counsel: customer data may not leave the EU.")
    real_hash = sources.hash_url
    sources.hash_url = lambda address, timeout=10.0: sources.digest(address)
    sw = Plumbline(path, root=root, clock=iter(range(1_900_000_000, 1_900_100_000)).__next__)
    try:
        pages = [sw.remember(f"Graphly docs page {i}: handles deep graph queries", [url(f"https://docs.graphly.test/p{i}")])
                 for i in (1, 2, 3)]
        a_fast = sw.assume("Graphly handles our 6-hop supplier queries", pages)
        a_host = sw.assume("The data must stay in our own EU cluster",
                           [sw.remember("Brief: keep data in our cluster", [file("brief.md")]),
                            sw.remember("Legal: data may not leave the EU", [file("legal.md")])])
        a_ops = sw.assume("The team can run Kubernetes",
                          [sw.remember("Platform lead says the team can run it", [user("platform lead, standup")])])
        decision = sw.decide("Recommend Graphly, self-hosted", [a_fast, a_host, a_ops])
        task = sw.add_task("Draft the rollout plan", implements=decision)
        return {"fast": a_fast, "host": a_host, "ops": a_ops, "decision": decision, "task": task,
                "changes": "legal.md"}
    finally:
        sw.close()
        sources.hash_url = real_hash
