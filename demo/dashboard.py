"""Build one linked dashboard from a real run of the LangGraph 0.6 -> 1.0 upgrade.

    python demo/dashboard.py                 # writes demo/keystone-dashboard.html
    python demo/dashboard.py -o out.html --open

Three snapshots are taken from the same Plumbline store: before the upgrade, right after it,
and after Foreman's real checks. Every panel is drawn from live Plumbline, Keystone and Foreman
data, and clicking a belief highlights it in all three.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import tempfile
import webbrowser
from pathlib import Path

from keystone import blast_radius
from keystone.bridge import push, weak_support
from keystone.ingest_repo import ingest_repo
from foreman.engine import PlanGovernor
from foreman.support import apply_support_signals
from plumbline import Plumbline
import plumbline.sources as sources

HERE = Path(__file__).parent
spec = importlib.util.spec_from_file_location("lg_run", HERE / "langgraph_upgrade" / "run.py")
lg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lg)

PL_LABELS = ("Source", "Fact", "Assumption", "Decision", "Task", "Question")


def plumbline_view(path: str, root: Path) -> dict:
    sw = Plumbline(path, root=str(root))
    try:
        data = sw.store.export()
    finally:
        sw.close()
    nodes = []
    for n in data["nodes"]:
        if n["label"] not in PL_LABELS:
            continue
        p = n["props"]
        nodes.append({"id": p["id"], "label": n["label"], "status": p.get("status", "valid"),
                      "text": p.get("text") or p.get("ref") or p["id"], "kind": p.get("kind")})
    ids = {n["id"] for n in nodes}
    edges = [{"src": e["src"], "dst": e["dst"], "type": e["type"]} for e in data["edges"]
             if e["src"] in ids and e["dst"] in ids]
    return {"nodes": nodes, "edges": edges}


def foreman_view(plan, decision) -> dict:
    return {"nodes": [{k: n.get(k) for k in ("id", "kind", "text", "status", "memory_ref", "uncertainty")}
                      for n in plan.nodes() if n["kind"] in ("Goal", "Assumption", "Action", "Check")],
            "edges": [{"src": e["src"], "dst": e["dst"], "rel": e["rel"]} for e in plan.edges()
                      if e["rel"] in ("REQUIRES", "IMPLEMENTS", "VALIDATED_BY")],
            "gate": {"route": decision.route, "reason": decision.reason, "check": decision.check,
                     "assumption": decision.assumption, "blocked": list(decision.blocked_actions)}}


def keystone_view(path: str) -> list[dict]:
    out = []
    for s in weak_support(path, min_lines=99):
        d = s.as_dict()
        out.append({k: d[k] for k in ("node", "kind", "text", "severity", "independent_lines",
                                       "independent_lines_declared", "citations", "roots", "exposure", "message")})
    return out


def main(out: Path, open_it: bool) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root, path = Path(tmp), f"{tmp}/dash.rl"
        site = root / "site"
        lg.unpack(lg.OLD, site)
        if sources.hash_url(f"{lg.DOCS}/concepts/low_level/") is None:
            sources.hash_url = lambda address, timeout=10.0: sources.digest(address)
        ids = lg.build_memory(path, root)
        meta = {"decision": ids["decision"], "task": ids["task"],
                "beliefs": {k: ids[k] for k in ("react", "cfg", "py")}}
        refs = {"a:react": ids["react"], "a:cfg": ids["cfg"], "a:py": ids["py"]}

        repo = ingest_repo(lg.HERE)
        try:
            blast = blast_radius(repo, "pkg:langgraph").as_dict()
        finally:
            repo.close()
        blast = {k: blast[k] for k in ("paths", "reachable", "may_targets")}

        phases = []

        def phase(title: str, blurb: str, plan, extra: dict | None = None) -> None:
            signals = weak_support(path)
            fresh = lg.build_plan(ids)
            without = PlanGovernor(fresh).decide("goal")
            apply_support_signals(plan, [s.as_dict() for s in signals])
            gate = PlanGovernor(plan).decide("goal")
            phases.append({"title": title, "blurb": blurb, "plumbline": plumbline_view(path, root),
                           "keystone": keystone_view(path), "foreman": foreman_view(plan, gate),
                           "gate_without_keystone": without.route, **(extra or {})})

        before_plan = lg.build_plan(ids)
        phase("Before the upgrade", "Beliefs about LangGraph 0.6, each tied to a real file or docs page.",
              before_plan)

        lg.unpack(lg.NEW, site)
        sw = Plumbline(path, root=str(root))
        try:
            flagged = sw.check()
        finally:
            sw.close()
        plan = lg.build_plan(ids)
        phase("The 1.0 files land",
              f"Plumbline re-hashed every source: {len(flagged['changed_sources'])} changed, "
              f"{len(flagged['stale'])} memories stale. Keystone re-scores what is left.", plan)
        push(path, weak_support(path), block=True)

        gov = PlanGovernor(plan)
        results = []
        for cid, aid in (("c:react", "a:react"), ("c:cfg", "a:cfg"), ("c:py", "a:py")):
            ok, why = lg.REAL_CHECKS[cid][1](site)
            gov.record_check(cid, ok, why)
            sw = Plumbline(path, root=str(root))
            try:
                sw.verify(refs[aid], ok, why, agent="foreman")
            finally:
                sw.close()
            results.append({"check": cid, "assumption": aid, "text": lg.REAL_CHECKS[cid][0], "ok": ok, "why": why})
        phase("Foreman runs real checks", "Each check runs Python against the 1.0 files. Results are written back to Plumbline.",
              plan, {"results": results})

    template = (HERE / "dashboard_template.html").read_text()
    data = json.dumps({"meta": meta, "blast": blast, "phases": phases}, default=str).replace("</", "<\\/")
    out.write_text(template.replace("/*__DATA__*/null", data, 1))
    print(f"wrote {out}")
    if open_it:
        webbrowser.open(out.resolve().as_uri())


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("-o", "--out", default=str(HERE / "keystone-dashboard.html"))
    ap.add_argument("--open", action="store_true")
    a = ap.parse_args()
    main(Path(a.out), a.open)
