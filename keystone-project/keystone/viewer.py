"""Self-contained interactive viewer for the Keystone demo.

The viewer is a static HTML file with the graph and analysis results embedded.
No server and no CDN: open it in a browser. Three scenes:

- Echo: evidence strands converge on shared roots.
- Keystone: remove the load-bearing node and watch claims collapse.
- Blast radius: a changed package lights only the reachable path.
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from . import Policy, blast_radius, independent_support, keystones
from .bridge import ingest_plumbline, weak_support
from .example import build as build_example, build_blast as build_blast_example, build_plumbline
from .fixtures import keystone_fixture, science_echo, software_blast

TEMPLATE = Path(__file__).parent / "static" / "keystone.html"


def _graph_export(graph) -> dict:
    return {"nodes": graph.nodes(), "edges": graph.edges()}


def example_data() -> dict:
    """The populated bee-decline example: research graph and code graph in one store."""
    g = build_example()
    research_kinds = {"Claim", "Paper", "Dataset", "Method"}
    nodes = g.nodes()
    research_ids = {n["id"] for n in nodes if n["kind"] in research_kinds}
    graph = {"nodes": nodes, "edges": g.edges()}
    research = {"nodes": [n for n in graph["nodes"] if n["id"] in research_ids],
                "edges": [e for e in graph["edges"] if e["src"] in research_ids]}
    code = {"nodes": [n for n in graph["nodes"] if n["id"] not in research_ids],
            "edges": [e for e in graph["edges"] if e["src"] not in research_ids]}
    claims = {}
    for c in sorted(n["id"] for n in nodes if n["kind"] == "Claim"):
        ind = independent_support(g, c, Policy())
        claims[c] = {"text": g.get(c).get("text", c), "support_count": ind.citation_count,
                     "independent_lines": ind.lines, "roots": ind.roots,
                     "paths": [p.as_dict() for p in ind.paths]}
    ranked = keystones(g, targets=list(claims), policy=Policy(), limit=5)
    br = blast_radius(g, "pkg:statsmodels", target_kinds=("EntryPoint", "Test"))
    return {
        "research": research,
        "claims": claims,
        "keystones": [r.as_dict() for r in ranked],
        "code": code,
        "blast": {"changed": "pkg:statsmodels", "targets": br.targets,
                  "must_targets": br.must_targets, "may_targets": br.may_targets,
                  "unresolved": br.unresolved,
                  "paths": {k: v.as_dict() for k, v in br.paths.items()},
                  "rerun_order": br.rerun_order},
    }


def blast_example_data() -> dict:
    """Orders-service graph with a precomputed blast radius for every package."""
    g = build_blast_example()
    results = {}
    for n in g.nodes("PackageVersion"):
        br = blast_radius(g, n["id"], target_kinds=("EntryPoint", "Test"))
        results[n["id"]] = {
            "name": n.get("name", n["id"]), "reachable": br.reachable,
            "must_targets": br.must_targets, "may_targets": br.may_targets,
            "unresolved": br.unresolved, "rerun_order": br.rerun_order,
            "paths": {k: v.as_dict() for k, v in br.paths.items()},
        }
    tests = sorted(n["id"] for n in g.nodes("Test"))
    return {"graph": {"nodes": g.nodes(), "edges": g.edges()}, "results": results, "tests": tests}


def bridge_example_data() -> dict | None:
    """Plumbline memory scored by Keystone, before and after a source changes. None if plumbline is absent."""
    try:
        from plumbline import Plumbline
    except ImportError:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        path = f"{tmp}/vendor-review.rl"
        ids = build_plumbline(path, tmp)

        def snapshot() -> dict:
            g = ingest_plumbline(path)
            try:
                graph = _graph_export(g)
            finally:
                g.close()
            return {"graph": graph, "signals": [s.as_dict() for s in weak_support(path)]}

        before = snapshot()
        Path(tmp, ids["changes"]).write_text("Counsel: EU-only hosting is now optional for non-personal data.")
        sw = Plumbline(path, root=tmp)
        try:
            checked = sw.check()
        finally:
            sw.close()
        after = snapshot()
        return {"ids": ids, "before": before, "after": after, "changed_source": ids["changes"],
                "stale": checked.get("stale", [])}


def demo_data() -> dict:
    """All data the viewer needs, computed from graph structure."""
    echo = science_echo()
    echo_policy = Policy(root_kinds=("Dataset",), support_edges=("SUPPORTED_BY",),
                         ancestry_edges=("DERIVES_FROM",))
    echo_ind = independent_support(echo, "C2", echo_policy)

    kg = keystone_fixture()
    k_policy = Policy(root_kinds=("Paper",), support_edges=("SUPPORTED_BY", "USES"),
                      ancestry_edges=("DERIVES_FROM",))
    k_targets = ["C1", "C2", "C3"]
    ranked = keystones(kg, targets=k_targets, policy=k_policy)
    top = ranked[0]
    after = {t: independent_support(kg, t, k_policy, exclude=top.node).lines for t in k_targets}
    before = {t: independent_support(kg, t, k_policy).lines for t in k_targets}

    sg = software_blast()
    br = blast_radius(sg, "pkg:httpcore", target_kinds=("EntryPoint", "Test"))

    return {
        "example": example_data(),
        "blastex": blast_example_data(),
        "echo": {
            "graph": _graph_export(echo),
            "target": "C2",
            "support_count": echo_ind.citation_count,
            "independent_lines": echo_ind.lines,
            "roots": echo_ind.roots,
            "paths": [p.as_dict() for p in echo_ind.paths],
        },
        "keystone": {
            "graph": _graph_export(kg),
            "targets": k_targets,
            "node": top.node,
            "text": top.text,
            "support_lost": top.support_lost,
            "targets_affected": top.targets_affected,
            "before": before,
            "after": after,
        },
        "blast": {
            "graph": _graph_export(sg),
            "changed": "pkg:httpcore",
            "targets": br.targets,
            "must_targets": br.must_targets,
            "may_targets": br.may_targets,
            "paths": {k: v.as_dict() for k, v in br.paths.items()},
            "rerun_order": br.rerun_order,
        },
        "bridge": bridge_example_data(),
        "honesty": (
            "Independence is a structural metric under a declared policy, not truth. "
            "Blast radius is limited to resolved static and observed edges."
        ),
    }


def render(data: dict | None = None) -> str:
    payload = json.dumps(data or demo_data(), separators=(",", ":"))
    html = TEMPLATE.read_text()
    return html.replace("__KEYSTONE_DATA__", payload)


def write(path: str | Path) -> Path:
    out = Path(path)
    out.write_text(render())
    return out
