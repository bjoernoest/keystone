"""Real upgrade: LangGraph 0.6 -> 1.0, on real package files and real checks.

    python demo/langgraph_upgrade/run.py

The sources are the real wheels (downloaded once, then cached). The change is a real swap of
the installed files. The checks run real Python against the new tree. Nothing is mocked except
that the app under migration is a small one written for this demo.

1. Plumbline records beliefs about LangGraph 0.6, each tied to a real file or docs page.
2. Keystone scores their independent support and the upgrade's blast radius on the app.
3. The 1.0 files replace the 0.6 files. Plumbline flags what went stale.
4. Keystone re-scores what is left. Foreman gates the plan, and real checks decide each belief.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from keystone import blast_radius
from keystone.bridge import push, weak_support
from keystone.ingest_repo import ingest_repo
from foreman.engine import PlanGovernor
from foreman.graph import PlanGraph
from foreman.support import apply_support_signals
from plumbline import Plumbline, file, url
import plumbline.sources as sources

HERE = Path(__file__).parent
WHEELS = HERE / ".wheels"
OLD = ["langgraph==0.6.11", "langgraph-prebuilt==0.6.4"]
NEW = ["langgraph==1.0.0", "langgraph-prebuilt==1.0.0"]
DOCS = "https://langchain-ai.github.io/langgraph"
BAR = "-" * 78


def say(title: str, *lines: str) -> None:
    print(f"\n{BAR}\n{title}\n{BAR}")
    for line in lines:
        print(line)


def unpack(specs: list[str], dest: Path) -> None:
    """Replace ``dest`` with the files of these wheels (downloaded once into a local cache)."""
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    for spec in specs:
        cache = WHEELS / spec
        if not list(cache.glob("*.whl")):
            subprocess.run([sys.executable, "-m", "pip", "download", spec, "--no-deps", "-q", "-d", str(cache)],
                           check=True)
        for wheel in cache.glob("*.whl"):
            zipfile.ZipFile(wheel).extractall(dest)


# ----------------------------------------------------------------------------- the real checks
CHECK_REACT = """
import warnings
warnings.simplefilter("error", DeprecationWarning)
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langgraph.prebuilt import create_react_agent
create_react_agent(GenericFakeChatModel(messages=iter([])), [])
"""
CHECK_CONFIG = """
from typing_extensions import TypedDict
from langgraph.graph import StateGraph
class S(TypedDict): x: int
class C(TypedDict): k: str
StateGraph(S, config_schema=C)
"""


def run_snippet(site: Path, code: str) -> tuple[bool, str]:
    env = {"PYTHONPATH": str(site), "PATH": "/usr/bin:/bin"}
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
    if p.returncode == 0:
        return True, "works (emits a deprecation warning)" if "eprecat" in p.stderr else "works"
    return False, (p.stderr.strip().splitlines() or ["failed"])[-1].split(": ", 1)[-1][:110]


def check_python(site: Path) -> tuple[bool, str]:
    from packaging.specifiers import SpecifierSet
    meta = next(site.glob("langgraph-*.dist-info")) / "METADATA"
    spec = next(l.split(": ", 1)[1] for l in meta.read_text().splitlines() if l.startswith("Requires-Python"))
    return "3.9" in SpecifierSet(spec), f"langgraph Requires-Python {spec}"


REAL_CHECKS = {
    "c:react": ("create_react_agent builds without deprecation", lambda site: run_snippet(site, CHECK_REACT)),
    "c:cfg": ("StateGraph(config_schema=...) still constructs", lambda site: run_snippet(site, CHECK_CONFIG)),
    "c:py": ("Python 3.9 is still supported", check_python),
}


# ----------------------------------------------------------------------------- memory and plan
def build_memory(path: str, root: Path) -> dict:
    sw = Plumbline(path, root=str(root))
    try:
        react = [sw.remember("chat_agent_executor.py defines create_react_agent", [file("site/langgraph/prebuilt/chat_agent_executor.py")])]
        react += [sw.remember(f"Docs page {i} builds agents with create_react_agent", [url(f"{DOCS}/{p}/")])
                  for i, p in enumerate(("how-tos/create-react-agent", "agents/agents"), 1)]
        cfg = [sw.remember("StateGraph accepts config_schema", [file("site/langgraph/graph/state.py")]),
               sw.remember("Docs: runtime config via config_schema", [url(f"{DOCS}/concepts/low_level/")])]
        py = [sw.remember("langgraph 0.6 supports Python 3.9", [file("site/langgraph-0.6.11.dist-info/METADATA")])]
        a = {"react": sw.assume("create_react_agent is the supported way to build our agent", react),
             "cfg": sw.assume("config_schema is how we pass runtime config", cfg),
             "py": sw.assume("Our Python 3.9 CI keeps working", py)}
        decision = sw.decide("Upgrade to LangGraph 1.0 with minimal code changes", list(a.values()))
        task = sw.add_task("Ship the upgrade", implements=decision)
        return {**a, "decision": decision, "task": task}
    finally:
        sw.close()


def build_plan(ids: dict) -> PlanGraph:
    g = PlanGraph()
    g.add_goal("goal", "Upgrade the app from LangGraph 0.6 to 1.0")
    beliefs = {"a:react": ("create_react_agent is supported", ids["react"]),
               "a:cfg": ("config_schema works", ids["cfg"]),
               "a:py": ("Python 3.9 CI keeps working", ids["py"])}
    for aid, (text, ref) in beliefs.items():
        g.add_assumption(aid, text, status="valid", uncertainty=0.4, memory_ref=ref)
    for cid, aid in (("c:react", "a:react"), ("c:cfg", "a:cfg"), ("c:py", "a:py")):
        g.add_check(cid, REAL_CHECKS[cid][0], cost=1.0, resolves=[aid])
    for aid, text, cost, needs in (("a:agent", "Port the agent builder", 3.0, ["a:react"]),
                                   ("a:config", "Port the runtime config", 2.0, ["a:cfg"]),
                                   ("a:ci", "Move CI to Python 3.10+", 1.0, ["a:py"])):
        g.add_action(aid, text, cost=cost)
        g.implements(aid, "goal")
        for n in needs:
            g.requires(aid, n)
    return g


def lines_table(signals) -> None:
    for s in signals:
        print(f"  {s.severity:<11} {s.node:<5} {s.citations} citation(s) -> {s.lines} independent line(s)   {s.text}")


def main(path: str, root: Path) -> None:
    site = root / "site"
    unpack(OLD, site)
    offline = sources.hash_url(f"{DOCS}/concepts/low_level/") is None
    if offline:
        print("(offline: docs pages are hashed by address, so they will never look changed)")
        sources.hash_url = lambda address, timeout=10.0: sources.digest(address)
    ids = build_memory(path, root)

    say("1. PLUMBLINE + KEYSTONE: what does the agent believe about LangGraph 0.6?",
        "Real files from the 0.6 wheels and real docs pages. Independent lines behind each belief:")
    lines_table(weak_support(path, min_lines=3))

    say("2. KEYSTONE: what can the upgrade reach in the app?")
    repo = ingest_repo(HERE)
    try:
        b = blast_radius(repo, "pkg:langgraph").as_dict()
    finally:
        repo.close()
    print(f"  reaches {b['reachable_count']} nodes; entry points and tests affected:")
    for t in b["may_targets"]:
        print(f"    {t}")
    print("  not reached: test_report.test_summarize")

    unpack(NEW, site)
    sw = Plumbline(path, root=str(root))
    try:
        flagged = sw.check()
    finally:
        sw.close()
    say("3. THE UPGRADE: the 1.0 files replace the 0.6 files",
        f"Plumbline re-hashed every source: {len(flagged['changed_sources'])} changed, "
        f"{len(flagged['stale'])} memories stale.")
    signals = weak_support(path)
    print("Keystone: the support that survives")
    lines_table(signals)
    print("  (the docs pages still look fine, but they are one origin and say nothing about the new code)")
    push(path, signals, block=True)

    plan = build_plan(ids)
    apply_support_signals(plan, [s.as_dict() for s in signals])
    gov = PlanGovernor(plan)
    say("4. FOREMAN: verify before acting, with real checks against the 1.0 files")
    memory_of = {"a:react": ids["react"], "a:cfg": ids["cfg"], "a:py": ids["py"]}
    done: set[str] = set()

    def run_check(cid: str, aid: str) -> None:
        ok, why = REAL_CHECKS[cid][1](site)
        gov.record_check(cid, ok, why)
        sw = Plumbline(path, root=str(root))
        try:
            sw.verify(memory_of[aid], ok, why, agent="foreman")
        finally:
            sw.close()
        done.add(cid)
        print(f"  verify {aid:<8} {'PASS' if ok else 'FAIL'}  {REAL_CHECKS[cid][0]}: {why[:70]}")

    for _ in range(3):
        d = gov.decide("goal")
        if d.route != "verify":
            break
        run_check(d.check, d.assumption)
    d = gov.decide("goal")
    print(f"\n  gate -> {d.route.upper()}: {d.reason}")
    if d.blocked_actions:
        print(f"  blocked: {', '.join(d.blocked_actions)}")
    print("\n  checking the rest so the report is complete:")
    for cid, aid in (("c:react", "a:react"), ("c:cfg", "a:cfg"), ("c:py", "a:py")):
        if cid not in done:
            run_check(cid, aid)

    sw = Plumbline(path, root=str(root))
    try:
        st = sw.get(ids["decision"])["status"]
        tk = sw.get(ids["task"])["status"]
    finally:
        sw.close()
    print(f"\n{BAR}\nPlumbline now says: decision {st}, task {tk}. The refuted beliefs took the decision with them; nothing unrelated reopened.\n{BAR}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", help="write the Plumbline store here instead of a temp dir")
    args = ap.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        main(args.keep or f"{tmp}/langgraph.rl", Path(tmp))
