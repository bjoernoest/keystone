"""Live Keystone dashboard: one server owns the store, an agent works, the page updates as it happens.

    python demo/live.py --open            # http://127.0.0.1:8765
    python demo/live.py --scenario migrate  # LangGraph 0.2.76 -> 1.0 on a legacy app, found by API diff
    python demo/live.py --port 9000

The server is the single writer of the Plumbline file. A watcher thread polls it, re-scores support
with Keystone, files questions for weak beliefs, and keeps Foreman's gate current. Everything that
changes is streamed to the browser. Use the buttons to start the simulated agent or to act as a human.

HTTP API (what a real agent would call instead of the buttons):
    GET  /api/state          full snapshot (graph, scores, gate, events)
    GET  /events             server-sent events: a message each time the snapshot changes
    POST /api/action         {"action": "upgrade" | "run_agent" | "run_llm" | "reverify" | "approve" | "reset", "belief": "react"}
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import dashboard as dash  # noqa: E402
import llm_agent  # noqa: E402  (also loads the LangGraph demo helpers as dash.lg)

from foreman.engine import PlanGovernor  # noqa: E402
from foreman.support import apply_support_signals  # noqa: E402
from keystone import blast_radius  # noqa: E402
from keystone.bridge import push, weak_support  # noqa: E402
from keystone.ingest_repo import ingest_repo  # noqa: E402
sys.path.insert(0, str(HERE / "langgraph_upgrade"))
import apidiff  # noqa: E402
import migrate  # noqa: E402
from plumbline import Plumbline, file  # noqa: E402
from plumbline.core import PlumblineError  # noqa: E402
import plumbline.sources as sources  # noqa: E402

lg = dash.lg
CHECKS = {"react": ("c:react", "a:react"), "cfg": ("c:cfg", "a:cfg"), "py": ("c:py", "a:py")}


class Live:
    OLD, NEW, APP = lg.OLD, lg.NEW, lg.HERE
    EXTRA_LLM = ["langchain==1.0.0"]

    def __init__(self, store: str | None = None) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        # the one shared Relate graph: Plumbline writes it, Keystone scores it, Foreman's plan links to it by id
        self.path = str(store) if store else f"{self.tmp.name}/live.rl"
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.cond = threading.Condition()
        self.version = 0
        self.events: list[dict] = []
        self.busy = False
        if sources.hash_url(f"{lg.DOCS}/concepts/low_level/") is None:
            sources.hash_url = lambda address, timeout=10.0: sources.digest(address)
        repo = ingest_repo(self.APP)
        try:
            b = blast_radius(repo, "pkg:langgraph").as_dict()
        finally:
            repo.close()
        self.blast = {k: b[k] for k in ("paths", "reachable", "may_targets")}
        self.reset()

    # ----------------------------------------------------------------- helpers
    def log(self, kind: str, text: str) -> None:
        self.events.append({"t": time.strftime("%H:%M:%S"), "kind": kind, "text": text})
        self.events = self.events[-200:]
        self._bump()

    def _bump(self) -> None:
        with self.cond:
            self.version += 1
            self.cond.notify_all()

    def pl(self) -> Plumbline:
        return Plumbline(self.path, root=str(self.root))

    def reset(self) -> None:
        with self.lock:
            self.site = self.root / "site"
            Path(self.path).unlink(missing_ok=True)
            lg.unpack(self.OLD, self.site)
            self.populate()
            self.gov = PlanGovernor(self.plan)
            self.results: list[dict] = []
            self.prev: dict = {}
            self.events = []
            self.signals = []
            self.rescore(quiet=True)
            self.log("info", getattr(self, "intro", "Store created on LangGraph 0.6. Waiting for work."))

    def populate(self) -> None:
        """Scenario hook: fills ids, refs, plan, checks, check_map and the agent's view of the task."""
        self.ids = lg.build_memory(self.path, self.root)
        self.refs = {"a:react": self.ids["react"], "a:cfg": self.ids["cfg"], "a:py": self.ids["py"]}
        self.meta_beliefs = {k: self.ids[k] for k in ("react", "cfg", "py")}
        self.check_map = CHECKS
        self.checks = dict(lg.REAL_CHECKS)
        self.workspace = llm_agent.Workspace(self.root, self.site)
        self.plan = lg.build_plan(self.ids)
        self.fresh = lambda: lg.build_plan(self.ids)

    def fix_file(self, key: str) -> str:
        return "work/app/agent.py"

    def prepare_llm(self) -> None:
        ws = self.workspace
        self.checks["c:react"] = ("our app builds its agent without deprecation",
                                  lambda site: ws.snippet(llm_agent.APP_BUILD_AGENT))
        self.checks["c:cfg"] = ("our app builds its workflow without deprecation",
                                lambda site: ws.snippet(llm_agent.APP_BUILD_WORKFLOW))

    def scripted_fix(self) -> None:
        """What the scripted agent does after the checks have failed (nothing in the default scenario)."""

    def rescore(self, quiet: bool = False) -> None:
        """Keystone scores the store, files questions for new weak beliefs, and Foreman's plan follows."""
        with self.lock:
            signals = weak_support(self.path)
            seen = {s.node: s.severity for s in signals}
            new = [s for s in signals if self.prev.get("sev", {}).get(s.node) != s.severity]
            if new:
                push(self.path, new, block=True)
            apply_support_signals(self.plan, [s.as_dict() for s in signals])
            self.signals = signals
            if not quiet:
                for s in new:
                    self.log("keystone", f"{s.node} is now {s.severity}: {s.citations} citation(s) -> "
                                         f"{s.lines} independent line(s). Question filed.")
            self.prev["sev"] = seen

    # ------------------------------------------------------------------- state
    def state(self) -> dict:
        with self.lock:
            fresh = PlanGovernor(self.fresh()).decide("goal").route
            gate = self.gov.decide("goal")
            return {"meta": {"decision": self.ids["decision"], "task": self.ids["task"],
                             "beliefs": self.meta_beliefs},
                    "blast": self.blast, "version": self.version, "busy": self.busy,
                    "events": self.events[-60:],
                    "phases": [{"title": "Live", "blurb": "", "plumbline": dash.plumbline_view(self.path, self.root),
                                "keystone": dash.keystone_view(self.path),
                                "foreman": dash.foreman_view(self.plan, gate),
                                "gate_without_keystone": fresh, "results": self.results}]}

    # ----------------------------------------------------------------- actions
    def watch(self) -> None:
        """Notice changes made outside this process's own actions (e.g. a file edited by hand)."""
        last = None
        while True:
            time.sleep(3)
            if self.busy:
                continue
            try:
                with self.lock:
                    sw = self.pl()
                    try:
                        flagged = sw.check()
                        fp = sw.store.fingerprint()
                    finally:
                        sw.close()
                    if fp != last:
                        if flagged["changed_sources"]:
                            self.log("plumbline", f"{len(flagged['changed_sources'])} source(s) changed; "
                                                  f"{len(flagged['stale'])} memories stale.")
                        last = fp
                        self.rescore()
                        self._bump()
            except Exception as exc:  # keep watching
                self.log("error", f"watcher: {exc}")

    def upgrade(self, llm: bool = False) -> None:
        with self.lock:
            self.log("agent", "Upgrading dependencies: langgraph 0.6.11 -> 1.0.0")
            lg.unpack(self.NEW + (self.EXTRA_LLM if llm else []), self.site)
            sw = self.pl()
            try:
                flagged = sw.check()
            finally:
                sw.close()
            self.log("plumbline", f"Re-hashed sources: {len(flagged['changed_sources'])} changed, "
                                  f"{len(flagged['stale'])} memories stale.")
            self.rescore()

    def run_check(self, key: str, who: str) -> bool:
        cid, aid = self.check_map[key]
        with self.lock:
            ok, why = self.checks[cid][1](self.site)
            self.gov.record_check(cid, ok, why)
            sw = self.pl()
            try:
                try:
                    sw.verify(self.refs[aid], ok, why, agent=who)
                except PlumblineError:
                    if not ok:
                        raise
                    # A refuted belief stays refuted; the fix is a new, evidenced belief.
                    mem = sw.remember(f"{self.checks[cid][0]}: {why}", [file(self.fix_file(key))])
                    self.refs[aid] = sw.assume(f"After the fix: {self.checks[cid][0]}", [mem])
                    sw.verify(self.refs[aid], True, why, agent=who)
                    self.log("plumbline", f"{aid}: the old belief stays refuted; a new one rests on the fixed code.")
            finally:
                sw.close()
            self.results = [r for r in self.results if r["check"] != cid] + [
                {"check": cid, "assumption": aid, "text": self.checks[cid][0], "ok": ok, "why": why}]
            self.log("foreman", f"{who}: {self.checks[cid][0]} -> {'PASS' if ok else 'FAIL'} ({why[:60]})")
            self.rescore()
        return ok

    def approve(self, key: str) -> None:
        cid, aid = self.check_map[key]
        with self.lock:
            self.gov.record_check(cid, True, "approved by a human")
            sw = self.pl()
            try:
                sw.verify(self.refs[aid], True, "approved by a human", agent="human")
            finally:
                sw.close()
            self.results = [r for r in self.results if r["check"] != cid] + [
                {"check": cid, "assumption": aid, "text": self.checks[cid][0], "ok": True,
                 "why": "approved by a human, overriding the check"}]
            self.log("human", f"Approved '{self.checks[cid][0]}' without running it.")
            self.rescore()

    def agent(self) -> None:
        """A scripted agent: it asks Foreman what to do and obeys, like a real one would."""
        self.busy = True
        try:
            self.log("agent", "Goal: upgrade the app from LangGraph 0.6 to 1.0")
            time.sleep(1.2)
            self.upgrade()
            time.sleep(1.5)
            done: set[str] = set()
            for _ in range(6):
                with self.lock:
                    d = self.gov.decide("goal")
                self.log("foreman", f"Gate says {d.route.upper()}: {d.reason}")
                time.sleep(1.2)
                if d.route == "verify" and d.check:
                    key = next(k for k, (c, _a) in self.check_map.items() if c == d.check)
                    done.add(d.check)
                    self.run_check(key, "agent")
                    time.sleep(1.2)
                    continue
                break
            for key, (cid, _a) in self.check_map.items():
                if cid not in done and not any(r["check"] == cid for r in self.results):
                    self.run_check(key, "agent")
                    time.sleep(0.8)
            self.scripted_fix()
            d = self.gov.decide("goal")
            self.log("foreman", f"Final gate: {d.route.upper()}. {d.reason}")
        except Exception as exc:
            self.log("error", f"agent: {exc}")
        finally:
            self.busy = False
            self._bump()

    def llm(self, no_hints: bool = False) -> None:
        """A real LLM does the upgrade on its own copy of the app; checks now look at that app."""
        self.busy = True
        try:
            self.prepare_llm()
            self.log("agent", f"LLM agent ({llm_agent.model_name()}) starts"
                              + (" with no hints about the gate" if no_hints else "") + ": upgrade the app to LangGraph 1.0")
            self.upgrade(llm=True)
            started = time.time()
            final = llm_agent.run(self, no_hints=no_hints)
            self.log("agent", f"LLM agent finished in {time.time() - started:.0f} s")
            d = self.gov.decide("goal")
            self.log("foreman", f"Final gate: {d.route.upper()}. {d.reason}")
            if final:
                self.log("agent", "llm summary: " + final[:400])
        except Exception as exc:
            self.log("error", f"llm agent: {exc}")
        finally:
            self.busy = False
            self._bump()

    def act(self, body: dict) -> dict:
        name, key = body.get("action"), body.get("belief")
        if name == "reset":
            self.reset()
        elif name == "upgrade":
            self.upgrade()
        elif name == "run_agent":
            if self.busy:
                return {"ok": False, "error": "agent already running"}
            threading.Thread(target=self.agent, daemon=True).start()
        elif name == "run_llm":
            if self.busy:
                return {"ok": False, "error": "agent already running"}
            threading.Thread(target=self.llm, kwargs={"no_hints": bool(body.get("no_hints"))}, daemon=True).start()
        elif name in ("reverify", "approve") and key in self.check_map:
            (self.run_check(key, "human") if name == "reverify" else self.approve(key))
        else:
            return {"ok": False, "error": "unknown action"}
        return {"ok": True}


class Migrate(Live):
    """LangGraph 0.2.76 -> 1.0 on a legacy app: the API diff finds what the app uses; its own tests are the checks."""
    OLD, NEW, APP = migrate.OLD, migrate.NEW, migrate.APP
    EXTRA_LLM: list[str] = []
    SOLUTION = HERE / "legacy_solution" / "app"

    def populate(self) -> None:
        probe = self.root / "new"
        lg.unpack(self.NEW, probe)
        changes = apidiff.diff(self.site, probe)
        hits = apidiff.affected(changes, self.APP / "app")
        rec = migrate.record_beliefs(self.path, self.root, self.site, hits)
        self.ids = {"decision": rec["decision"], "task": rec["task"]}
        self.meta_beliefs = rec["beliefs"]
        self.refs = {f"a:{f}": r for f, r in rec["beliefs"].items()}
        self.workspace = llm_agent.Workspace(self.root, self.site, self.APP)
        self.plan, self.checks = migrate.build_plan(self.site, self.workspace.work, rec["beliefs"])
        self.check_map = {f: (f"c:{f}", f"a:{f}") for f in rec["beliefs"]}
        self.fresh = lambda: migrate.build_plan(self.site, self.workspace.work, rec["beliefs"])[0]
        self.goal = "LangGraph 0.2.76 to 1.0.0 (a legacy app; many APIs were removed, moved or deprecated)"
        self.check_keys = list(rec["beliefs"])
        self.intro = (f"API diff 0.2.76 -> 1.0.0: {len(changes)} changes in the library, {len(hits)} used by this app "
                      f"({len({h.split(':')[0] for c in hits for h in c.hits})} files). Waiting for work.")
        self.api_changes = "\n".join(f"{c.kind}: {c.module}.{c.name} - {c.detail} (used at {', '.join(c.hits[:3])})"
                                     for c in hits)

    def fix_file(self, key: str) -> str:
        return f"work/app/{key}"

    def prepare_llm(self) -> None:
        pass

    def scripted_fix(self) -> None:
        self.log("agent", "Checks failed. Porting the app to the 1.0 API (reference migration).")
        for f in sorted(self.SOLUTION.glob("*.py")):
            if f.name != "__init__.py":
                (self.workspace.work / "app" / f.name).write_text(f.read_text())
                self.log("agent", f"wrote app/{f.name}")
                time.sleep(0.8)
        for key in self.check_map:
            if not self.results or any(r["check"] == f"c:{key}" and not r["ok"] for r in self.results):
                self.run_check(key, "agent")
                time.sleep(0.8)


LIVE: Live


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a) -> None:
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self.path = self.path.split("?")[0]
        if self.path in ("/", "/index.html"):
            html = (HERE / "dashboard_template.html").read_text()
            self._send(200, html.encode(), "text/html; charset=utf-8")
        elif self.path == "/api/state":
            self._send(200, json.dumps(LIVE.state(), default=str).encode(), "application/json")
        elif self.path == "/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            seen = -1
            try:
                while True:
                    with LIVE.cond:
                        LIVE.cond.wait_for(lambda: LIVE.version != seen, timeout=15)
                        seen_now = LIVE.version
                    msg = f"data: {seen_now}\n\n" if seen_now != seen else ": ping\n\n"
                    seen = seen_now
                    self.wfile.write(msg.encode())
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self) -> None:
        if self.path != "/api/action":
            return self._send(404, b"not found", "text/plain")
        n = int(self.headers.get("Content-Length") or 0)
        try:
            out = LIVE.act(json.loads(self.rfile.read(n) or b"{}"))
        except Exception as exc:
            out = {"ok": False, "error": str(exc)}
        self._send(200, json.dumps(out).encode(), "application/json")


def main() -> None:
    global LIVE
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--open", action="store_true")
    ap.add_argument("--scenario", choices=["upgrade", "migrate"], default="upgrade",
                    help="upgrade: LangGraph 0.6 -> 1.0 (3 beliefs); migrate: 0.2.76 -> 1.0 on a legacy app (API diff)")
    ap.add_argument("--store", default=str(HERE.parent / ".keystone" / "store.rl"),
                    help="the shared Relate graph file (default: .keystone/store.rl; deleted and rebuilt on reset)")
    a = ap.parse_args()
    LIVE = (Migrate if a.scenario == "migrate" else Live)(a.store)
    threading.Thread(target=LIVE.watch, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    url = f"http://127.0.0.1:{a.port}/"
    print(f"Keystone live dashboard: {url}   (Ctrl-C to stop)")
    print(f"Shared Relate store: {a.store}")
    if a.open:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
