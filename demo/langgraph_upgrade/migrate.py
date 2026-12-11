"""What will a big upgrade break? LangGraph 0.2.76 -> 1.0.0 on a legacy app, found from the libraries themselves.

    python demo/langgraph_upgrade/migrate.py

1. Both library versions are unpacked and diffed with ``ast`` (``apidiff.py``): removed and moved symbols,
   changed parameters, new deprecations. Nothing is imported or executed.
2. The diff is matched against the app's own code. Only the changes the app actually uses matter.
3. Plumbline records one belief per affected app file, each backed by the real 0.2.76 library files.
4. The 1.0 files replace the 0.2 files. Plumbline flags what went stale; Keystone scores what is left.
5. Foreman gates the plan and real checks (the app's own tests, deprecations as errors) decide each belief.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import apidiff  # noqa: E402
import run as lg  # noqa: E402

sys.path.insert(0, str(HERE.parent))
import llm_agent  # noqa: E402

from foreman.engine import PlanGovernor  # noqa: E402
from foreman.graph import PlanGraph  # noqa: E402
from foreman.support import apply_support_signals  # noqa: E402
from keystone.bridge import push, weak_support  # noqa: E402
from plumbline import Plumbline, file, url  # noqa: E402
from plumbline.core import PlumblineError  # noqa: E402
import plumbline.sources as sources  # noqa: E402

APP = HERE.parent / "legacy_app"
OLD = ["langgraph==0.2.76"]
NEW = ["langgraph==1.0.0", "langgraph-prebuilt==1.0.0", "langchain==1.0.0"]
BAR = lg.BAR


def lib_path(site: Path, module: str) -> str | None:
    base = Path(*module.split("."))
    for rel in (base.with_suffix(".py"), base / "__init__.py"):
        if (site / rel).exists():
            return f"site/{rel}"
    return None


def group_by_file(changes: list[apidiff.Change]) -> dict[str, list[apidiff.Change]]:
    out: dict[str, list[apidiff.Change]] = {}
    for c in changes:
        for f in sorted({h.split(":")[0] for h in c.hits}):
            out.setdefault(f, []).append(c)
    return out


def record_beliefs(path: str, root: Path, site: Path, hits: list[apidiff.Change]) -> dict:
    """One belief per affected app file, backed by the real library files it depends on."""
    sw = Plumbline(path, root=str(root))
    try:
        beliefs = {}
        for f, cs in group_by_file(hits).items():
            refs = []
            for c in cs:
                src = lib_path(site, c.module)
                if src:
                    refs.append(sw.remember(f"{c.module} provides {c.name}", [file(src)]))
            refs.append(sw.remember(f"Docs describe the API that {f} uses", [url(f"{lg.DOCS}/concepts/low_level/")]))
            beliefs[f] = sw.assume(f"app/{f} keeps working on LangGraph 1.0", refs)
        decision = sw.decide("Upgrade to LangGraph 1.0", list(beliefs.values()))
        task = [sw.add_task(f"Port app/{f}", implements=decision) for f in beliefs][0]
        return {"beliefs": beliefs, "decision": decision, "task": task}
    finally:
        sw.close()


def build_plan(site: Path, work: Path, beliefs: dict) -> tuple[PlanGraph, dict]:
    plan = PlanGraph()
    plan.add_goal("goal", "Upgrade the app from LangGraph 0.2 to 1.0")
    checks = {}
    for f, ref in beliefs.items():
        aid, cid = f"a:{f}", f"c:{f}"
        plan.add_assumption(aid, f"app/{f} keeps working", status="valid", uncertainty=0.4, memory_ref=ref)
        checks[cid] = (f"tests for app/{f} pass with no deprecations", pytest_check(site, work, f), aid)
        plan.add_check(cid, checks[cid][0], cost=1.0, resolves=[aid])
        plan.add_action(f"act:{f}", f"Port app/{f}", cost=2.0)
        plan.implements(f"act:{f}", "goal")
        plan.requires(f"act:{f}", aid)
    return plan, checks


def pytest_check(site: Path, work: Path, name: str):
    stem = name.removesuffix(".py")

    def run(_site: Path) -> tuple[bool, str]:
        env = {"PYTHONPATH": f"{site}:{work}", "PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}
        p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider",
                            "-W", "error::DeprecationWarning", "-W", "ignore:AgentStatePydantic:DeprecationWarning", f"tests/test_{stem}.py"],
                           capture_output=True, text=True, cwd=work, env=env)
        if p.returncode == 0:
            return True, "tests pass with deprecations as errors"
        last = [l for l in p.stdout.splitlines() if l.startswith("E ")] or p.stdout.splitlines()[-1:] or ["failed"]
        return False, last[-1].lstrip("E ").strip()[:110]
    return run


class Harness:
    """Just enough of the live server's surface for the tool loop in ``llm_agent`` (see demo/live.py)."""

    def __init__(self, path, root, ws, plan, checks, beliefs, signals, hits, llm) -> None:
        self.path, self.root, self.workspace, self.checks, self.refs = path, root, ws, checks, dict(beliefs)
        self.gov, self.signals, self.results, self.llm = PlanGovernor(plan), signals, [], llm
        self.goal = "LangGraph 0.2.76 to 1.0.0 (a legacy app; many APIs were removed, moved or deprecated)"
        self.check_keys = [c[2:] for c in checks]
        self.api_changes = "\n".join(f"{c.kind}: {c.module}.{c.name} - {c.detail} (used at {', '.join(c.hits[:3])})"
                                     for c in hits)

    def log(self, kind: str, text: str) -> None:
        print(f"  [{kind}] {text}")

    def run_check(self, key: str, who: str) -> bool:
        cid = f"c:{key}"
        label, fn, aid = self.checks[cid]
        ok, why = fn(None)
        self.gov.record_check(cid, ok, why)
        sw = Plumbline(self.path, root=str(self.root))
        try:
            try:
                sw.verify(self.refs[key], ok, why, agent=who)
            except PlumblineError:
                if not ok:
                    raise
                # A refuted belief stays refuted; the fix is a new, evidenced belief.
                mem = sw.remember(f"{label}: {why}", [file(f"work/app/{key}")])
                self.refs[key] = sw.assume(f"After the fix: {label}", [mem])
                sw.verify(self.refs[key], True, why, agent=who)
        finally:
            sw.close()
        self.results = [r for r in self.results if r["check"] != cid] + [{"check": cid, "ok": ok, "why": why}]
        print(f"  verify {aid:<14} {'PASS' if ok else 'FAIL'}  {who}: {why}")
        return ok


def main(path: str, root: Path, llm: bool = False, client=None, no_hints: bool = False) -> None:
    site, probe = root / "site", root / "new"
    lg.unpack(OLD, site)
    lg.unpack(NEW, probe)
    if sources.hash_url(f"{lg.DOCS}/concepts/low_level/") is None:
        print("(offline: docs pages are hashed by address, so they will never look changed)")
        sources.hash_url = lambda address, timeout=10.0: sources.digest(address)

    changes = apidiff.diff(site, probe)
    kinds: dict[str, int] = {}
    for c in changes:
        kinds[c.kind] = kinds.get(c.kind, 0) + 1
    hits = apidiff.affected(changes, APP / "app")
    say = lg.say
    say("1. API DIFF: langgraph 0.2.76 -> 1.0.0, read from the wheels (nothing imported)",
        f"{len(changes)} changes in the public API: " + ", ".join(f"{n} {k}" for k, n in sorted(kinds.items())),
        f"{len(hits)} of them are used by this app. The other {len(changes) - len(hits)} do not matter to it:")
    for c in hits:
        print(f"  {c.kind:<10} {c.module}.{c.name}\n             {c.detail[:88]}\n             used at {', '.join(c.hits[:3])}")

    by_file = group_by_file(hits)
    ids = record_beliefs(path, root, site, hits)
    beliefs = ids["beliefs"]

    say("2. PLUMBLINE + KEYSTONE: what the agent believes before the upgrade",
        "One belief per affected file, backed by the real 0.2.76 library files. Independent lines behind each:")
    lg.lines_table(weak_support(path, min_lines=3))

    lg.unpack(NEW, site)
    sw = Plumbline(path, root=str(root))
    try:
        flagged = sw.check()
    finally:
        sw.close()
    say("3. THE UPGRADE: the 1.0 files replace the 0.2.76 files",
        f"Plumbline re-hashed every source: {len(flagged['changed_sources'])} changed, "
        f"{len(flagged['stale'])} memories stale.")
    signals = weak_support(path)
    print("Keystone: the support that survives")
    lg.lines_table(signals)
    push(path, signals, block=True)

    ws = llm_agent.Workspace(root, site, APP)
    plan, checks = build_plan(site, ws.work, beliefs)
    apply_support_signals(plan, [s.as_dict() for s in signals])
    h = Harness(path, root, ws, plan, checks, beliefs, signals, hits, llm)

    say("4. FOREMAN: verify before acting, with the app's own tests as real checks")
    if llm:
        print(f"  LLM agent ({llm_agent.model_name()}) takes over. Foreman's gate refuses its edits until it has verified.\n")
        llm_agent.run(h, client=client, no_hints=no_hints)
    else:
        for _ in range(len(checks)):
            d = h.gov.decide("goal")
            if d.route != "verify" or d.check not in checks:
                break
            h.run_check(d.check[2:], "foreman")
        print(f"\n  gate -> {h.gov.decide('goal').route.upper()}: {h.gov.decide('goal').reason}")
        print("\n  checking the rest so the report is complete:")
        for cid in checks:
            if not any(r["check"] == cid for r in h.results):
                h.run_check(cid[2:], "foreman")
    d = h.gov.decide("goal")
    print(f"\n  final gate -> {d.route.upper()}: {d.reason}")
    if d.blocked_actions:
        print(f"  blocked: {', '.join(d.blocked_actions)}")
    print(f"\n{BAR}\nFiles the diff did not flag (report.py) were never touched. "
          f"Files it flagged are the ones whose tests now fail.\n{BAR}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", help="write the Plumbline store here instead of a temp dir")
    ap.add_argument("--llm", action="store_true", help="let a real LLM do the migration (needs credentials)")
    ap.add_argument("--no-hints", action="store_true", help="with --llm: do not tell the model the gate refuses edits")
    args = ap.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        main(args.keep or f"{tmp}/migrate.rl", Path(tmp), args.llm, no_hints=args.no_hints)
