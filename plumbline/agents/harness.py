"""The swarm harness: model-driven agents that coordinate only through Plumbline.

The graph is seeded from the scenario (the Researcher's and Analyst's initial
output), then the agents work, **in parallel**. The harness never picks work:
each agent asks ``next_step`` over MCP and a model decides how to carry it out:
whether an assumption still holds, what a task delivers, what to recommend
after a contradiction. The harness only:

- runs each agent's tool loop (Plumbline tools over MCP, plus read_file/list_files),
- checks afterwards that the item was resolved (adherence), or that it was
  reopened under the agent, which is not the agent's fault,
- applies the world change and runs ``check`` between the two phases,
- runs the Analyst whenever a decision that still has tasks becomes invalid.

Concurrency and replay. Model calls run concurrently; every operation on the
graph (each tool call, each ``next_step``, each check the harness makes for an
agent) goes through a :class:`Sequencer`. Recording logs the order in which
agents touched the graph; replay forces the same order. With the same order the
graph, the simulated clock and every tool result are identical, so a recorded
parallel run replays byte for byte. Idle agents wait for the graph version to
move instead of polling on a timer, which keeps waiting deterministic too.
"""
from __future__ import annotations

import asyncio
import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from mcp import Client

from .. import demo
from ..core import id_key
from ..mcp_server import build_server
from . import prompts as P
from .llm import LLM, tool_uses, usage_tokens

MAX_ROUNDS = 16
MAX_FAILURES = 2
LEASE = 600

ROLE_TOOLS = {
    "researcher": ["why", "read_file", "list_files", "recall", "remember", "verify", "contradict", "note"],
    "analyst": ["why", "read_file", "list_files", "recall", "decide", "retitle", "status", "note"],
    "worker": ["why", "read_file", "list_files", "recall", "complete", "note"],
}
ROSTER = [  # (agent id, role, accepted next_step actions)
    ("researcher", "researcher", ["verify"]),
    ("worker-1", "worker", ["redo_task", "do_task"]),
    ("worker-2", "worker", ["redo_task", "do_task"]),
]
SYSTEMS = {"researcher": P.RESEARCHER, "worker": P.WORKER, "analyst": P.ANALYST}

READ_ONLY = {"why", "recall", "status", "riskiest", "query", "notices"}

LOCAL_TOOLS = [
    {"name": "read_file", "description": "Read a text file from the project (path relative to the project root).",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"],
                      "additionalProperties": False}},
    {"name": "list_files", "description": "List files under a directory of the project (default: the root).",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string", "default": "."}},
                      "additionalProperties": False}},
]


class AgentFailure(RuntimeError):
    pass


class ReplayOrderMismatch(RuntimeError):
    pass


class Sequencer:
    """Serialises graph operations and records (or replays) which agent went when.

    mode "record": operations run in arrival order, which is logged.
    mode "replay": an agent's operation waits until the log says it is that agent's turn.
    """

    def __init__(self, replay_order: list[str] | None = None, timeout: float = 30.0):
        self.replay = replay_order
        self.order: list[str] = []
        self.version = 0
        self.timeout = timeout
        self._cond = asyncio.Condition()

    async def op(self, agent: str, fn: Callable[[], Awaitable[Any]],
                 changed: Callable[[Any], bool] = lambda _: True) -> Any:
        """Run ``fn`` as ``agent``'s next operation. ``changed(result)`` says whether the graph
        moved; only then do idle agents wake up (reads and idle polls must not wake anyone)."""
        async with self._cond:
            if self.replay is not None:
                try:
                    # asyncio.timeout, not wait_for: on Python 3.11 wait_for waits in a second task,
                    # which can deadlock on the condition's lock when several agents are cancelled.
                    async with asyncio.timeout(self.timeout):
                        await self._cond.wait_for(
                            lambda: len(self.order) < len(self.replay) and self.replay[len(self.order)] == agent)
                except TimeoutError:
                    pos = len(self.order)
                    want = self.replay[pos] if pos < len(self.replay) else "(end of recording)"
                    raise ReplayOrderMismatch(f"step {pos}: {agent} wants to act, recording says {want}") from None
            self.order.append(agent)
            moved = True
            try:
                result = await fn()
                moved = changed(result)
                return result
            finally:
                if moved:
                    self.version += 1
                self._cond.notify_all()

    async def wait_for_change(self, since: int, stop: Callable[[], bool]) -> None:
        async with self._cond:
            await self._cond.wait_for(lambda: self.version > since or stop())


@dataclass
class Stats:
    llm_calls: Counter = field(default_factory=Counter)
    tool_calls: Counter = field(default_factory=Counter)
    tool_errors: int = 0
    unresolved_turns: int = 0
    interrupted_turns: int = 0     # the item was reopened under the agent (not its fault)
    nudges: int = 0
    notices_seen: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    rework_llm_calls: int = 0      # calls spent redoing work / re-planning after the change
    recheck_llm_calls: int = 0     # calls spent re-checking after the change

    def as_dict(self) -> dict:
        return {"llm_calls": sum(self.llm_calls.values()), "llm_calls_by_agent": dict(sorted(self.llm_calls.items())),
                "tool_calls": sum(self.tool_calls.values()), "tool_errors": self.tool_errors,
                "unresolved_turns": self.unresolved_turns, "interrupted_turns": self.interrupted_turns,
                "nudges": self.nudges, "notices_seen": self.notices_seen,
                "input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
                "cache_read_tokens": self.cache_read_tokens,
                "rework_llm_calls": self.rework_llm_calls, "recheck_llm_calls": self.recheck_llm_calls}


class Swarm:
    def __init__(self, run: demo.Run, llm: LLM, client: Client, seq: Sequencer,
                 trace: Callable[[str, str, str], None] | None = None):
        self.trace = trace or (lambda agent, kind, text: None)
        self.run = run
        self.rx = run.rx
        self.llm = llm
        self.client = client
        self.seq = seq
        self.stats = Stats()
        self.failures: Counter = Counter()
        self.transcripts: list[dict] = []
        self.after_change = False
        self.tools: dict[str, list[dict]] = {}
        self.idle_at: dict[str, int] = {}
        self.finished = False
        self.marker = 0  # Change seq at the world change; summaries count changes after it

    # ------------------------------------------------------------------ tools
    async def load_tools(self) -> None:
        listed = {t.name: t for t in (await self.client.list_tools()).tools}
        local = {t["name"]: t for t in LOCAL_TOOLS}
        for role, names in ROLE_TOOLS.items():
            out = []
            for name in sorted(names):
                if name in local:
                    out.append(local[name])
                    continue
                t = listed[name]
                schema = json.loads(json.dumps(t.input_schema))
                # the harness fills in `agent` so an agent cannot act under another name
                schema.get("properties", {}).pop("agent", None)
                if "required" in schema:
                    schema["required"] = [r for r in schema["required"] if r != "agent"]
                out.append({"name": name, "description": t.description or name, "input_schema": schema})
            self.tools[role] = out

    def _local(self, name: str, args: dict) -> tuple[str, bool]:
        root = self.run.workdir.resolve()
        target = (root / str(args.get("path", "."))).resolve()
        if root != target and root not in target.parents:
            return "error: path is outside the project", True
        if name == "read_file":
            if not target.is_file():
                return f"error: no such file: {args.get('path')}", True
            return target.read_text(errors="replace"), False
        if not target.is_dir():
            return f"error: no such directory: {args.get('path')}", True
        files = sorted(str(p.relative_to(root)) for p in target.rglob("*")
                       if p.is_file() and p.suffix != ".rl" and ".rl." not in p.name and "transcripts" not in p.parts)
        return "\n".join(files), False

    async def mcp(self, agent: str, name: str, args: dict) -> Any:
        """A sequenced MCP call on behalf of ``agent`` (the harness's own calls go here too)."""
        async def go():
            self.run.clock.tick()
            return await self.client.call_tool(name, {**args, "agent": agent})

        def changed(r) -> bool:
            if r.is_error or name in READ_ONLY:
                return False
            return not (name == "next_step" and (r.structured_content or {}).get("action") == "idle")
        return await self.seq.op(agent, go, changed)

    async def observe(self, agent: str, fn: Callable[[], Any]) -> Any:
        """A sequenced read of the graph, so replay sees the same state at the same point."""
        async def go():
            return fn()
        return await self.seq.op(agent, go, lambda _: False)

    async def call(self, agent: str, name: str, args: dict) -> tuple[str, bool]:
        self.stats.tool_calls[name] += 1
        if name in ("read_file", "list_files"):
            out, err = await self.observe(agent, lambda: self._local(name, args))
        else:
            r = await self.mcp(agent, name, args)
            if r.is_error:
                out, err = (r.content[0].text if r.content else "error"), True
            else:
                data = r.structured_content or {}
                self.stats.notices_seen += len(data.get("notices", []) if isinstance(data, dict) else [])
                out, err = json.dumps(data, sort_keys=True), False
        self.stats.tool_errors += int(err)
        self.trace(agent, "tool", _summary(name, args, out, err))
        return out, err

    # ------------------------------------------------------------------- turns
    async def turn(self, agent: str, role: str, prompt: str, kind: str,
                   resolved: Callable[[], str]) -> str:
        """Run one item to the end. ``resolved`` returns "ok", "interrupted" or "open"."""
        mission = self.run.scenario.get("mission") or (
            'The project is described in brief.md. Source documents live under docs/. '
            'Files are the source of truth; memory can be out of date.')
        system = SYSTEMS[role].format(agent=agent, mission=mission)
        tools = self.tools[role]
        messages: list[dict] = [{"role": "user", "content": prompt}]
        nudged = False
        for _ in range(MAX_ROUNDS):
            resp = await self.llm.create(agent=agent, system=system, tools=tools, messages=messages, role=role)
            self.stats.llm_calls[agent] += 1
            i, o = usage_tokens(resp)
            self.stats.input_tokens += i
            self.stats.output_tokens += o
            self.stats.cache_read_tokens += int((resp.get("usage") or {}).get("cache_read_input_tokens") or 0)
            if self.after_change and kind in ("redo_task", "replan"):
                self.stats.rework_llm_calls += 1
            if self.after_change and kind == "verify":
                self.stats.recheck_llm_calls += 1
            messages.append({"role": "assistant", "content": resp["content"]})
            for b in resp["content"]:
                if b.get("type") == "text" and b.get("text", "").strip():
                    self.trace(agent, "says", b["text"].strip())
            if resp.get("stop_reason") == "refusal":
                break
            if resp.get("stop_reason") == "pause_turn":
                continue
            uses = tool_uses(resp)
            if not uses:
                state = await self.observe(agent, resolved)
                if state != "open" or nudged:
                    break
                nudged = True
                self.stats.nudges += 1
                messages.append({"role": "user", "content":
                                 "The item is not resolved yet. Finish it with the tools as instructed."})
                continue
            results = []
            for u in uses:
                out, err = await self.call(agent, u["name"], u.get("input") or {})
                results.append({"type": "tool_result", "tool_use_id": u["id"], "content": out,
                                **({"is_error": True} if err else {})})
            messages.append({"role": "user", "content": results})
        self.transcripts.append({"agent": agent, "kind": kind, "messages": messages})
        state = await self.observe(agent, resolved)
        if state == "open":
            self.stats.unresolved_turns += 1
        elif state == "interrupted":
            self.stats.interrupted_turns += 1
        return state

    # ------------------------------------------------------------------- steps
    def _status(self, node_id: str) -> str:
        return self.rx.get(node_id)["status"]

    def _task_state(self, agent: str, tid: str) -> str:
        if self._status(tid) == "done":
            return "ok"
        if self.rx._holder(tid) != agent:  # reopened under the agent: it was told to stop
            return "interrupted"
        return "open"

    async def handle(self, agent: str, role: str, step: dict) -> None:
        sid, action = step["id"], step["action"]
        key = self.run.key(sid)
        ctx = json.dumps(step.get("context", {}), indent=1, sort_keys=True)
        self.run.log.append({"phase": "after_change" if self.after_change else "initial",
                             "agent": agent, "action": action, "id": key})
        if action == "verify":
            if self.after_change:
                self.run.re_checks += 1
            is_a = step["kind"] == "Assumption"
            prompt = P.VERIFY.format(
                id=sid, kind=step["kind"], kind_lower=step["kind"].lower(), text=step["text"], context=ctx,
                false_step=(P.FALSE_STEP_ASSUMPTION if is_a else P.FALSE_STEP_FACT).format(id=sid),
                contradict_scope=(P.SCOPE_ASSUMPTION if is_a else P.SCOPE_FACT).format(id=sid))

            def state() -> str:
                return "ok" if self._status(sid) not in ("stale", "unverified") else "open"
            outcome = await self.turn(agent, role, prompt, "verify", state)

            def report() -> None:
                new = self._status(sid)
                if self.after_change or new != "valid":
                    self.run.say(f"   {agent} re-checks {key}: {new}")
                if new == "contradicted":
                    # from the log, not the current state: in a parallel run that has already moved on
                    inv = self.rx.store.q("MATCH (c:Change {to: 'invalid'})-[:ON]->(d:Decision) WHERE c.seq > $m "
                                          "RETURN DISTINCT d.id AS id", m=self.marker)
                    reo = self.rx.store.q("MATCH (c:Change {to: 'reopened'})-[:ON]->(t:Task) WHERE c.seq > $m "
                                          "RETURN DISTINCT t.id AS id", m=self.marker)
                    self.run.say(f"7. {key} contradicted -> invalid: "
                                 f"{', '.join(self.run.keys(sorted((r['id'] for r in inv), key=id_key)))}; "
                                 f"reopened: {', '.join(self.run.keys(sorted((r['id'] for r in reo), key=id_key)))}")
            await self.observe(agent, report)
        else:
            prompt = P.TASK.format(action=action, id=sid, text=step["text"], context=ctx,
                                   redo_note=P.REDO_NOTE if action == "redo_task" else "")
            outcome = await self.turn(agent, role, prompt, action, lambda: self._task_state(agent, sid))

            def report() -> None:
                if outcome == "ok" and action == "redo_task":
                    self.run.redone.append(sid)
                    self.run.say(f"   {agent} redoes {key}: {self.rx.get(sid)['text']}")
                if outcome == "interrupted":
                    self.run.say(f"   {agent} stopped {key}: it was reopened while in progress")
            await self.observe(agent, report)
        if outcome == "open":
            await self.mcp(agent, "release", {"id": sid, "note": f"{agent} could not finish this item."})
            self.failures[sid] += 1
            self.run.say(f"   ! {agent} did not resolve {key}; released it")
            if self.failures[sid] >= MAX_FAILURES:
                raise AgentFailure(f"{key} ({sid}) unresolved after {MAX_FAILURES} attempts")

    def _invalid_with_tasks(self) -> list[dict]:
        rows = self.rx.store.q("MATCH (t:Task)-[:IMPLEMENTS]->(d:Decision {status: 'invalid'}) "
                               "RETURN d.id AS id, d.text AS text, collect(t.id) AS tasks")
        return sorted(rows, key=lambda r: id_key(r["id"]))

    def _replan_prompt(self, rows: list[dict]) -> str:
        q = self.rx.store.q
        invalid = sorted(q("MATCH (d:Decision {status: 'invalid'}) RETURN d.id AS id, d.text AS text"),
                         key=lambda r: id_key(r["id"]))
        valid = sorted(q("MATCH (d:Decision {status: 'valid'}) RETURN d.id AS id, d.text AS text"),
                       key=lambda r: id_key(r["id"]))
        valid_assumptions = sorted(q("MATCH (a:Assumption) WHERE a.status IN ['valid', 'unverified'] "
                                     "RETURN a.id AS id, a.text AS text"), key=lambda r: id_key(r["id"]))
        broken = [r["id"] for r in q("MATCH (a:Assumption {status: 'contradicted'}) RETURN a.id AS id")]
        notes = self.rx._notes([*broken, *(r["id"] for r in invalid)])
        tasks = sorted({t for r in rows for t in r["tasks"]}, key=id_key)
        line = lambda r: f'- {r["id"]}: "{r["text"]}"'  # noqa: E731
        return P.REPLAN.format(
            invalid=", ".join(r["id"] for r in invalid), reopened=", ".join(tasks),
            invalid_lines="\n".join(line(r) for r in invalid),
            task_lines="\n".join(f'- {t}: "{self.rx.get(t)["text"]}"' for t in tasks),
            valid_lines="\n".join(line(r) for r in valid),
            assumption_lines="\n".join(line(r) for r in valid_assumptions),
            notes="\n".join(f'- on {n["about"]} by {n["by"]}: {n["text"]}' for n in notes) or "- (none)")

    # ----------------------------------------------------------------- loops
    def _all_idle(self, version: int) -> bool:
        names = [a for a, _, _ in ROSTER] + ["analyst"]
        return all(self.idle_at.get(n) == version for n in names)

    async def _go_idle(self, agent: str) -> int:
        """Mark ``agent`` idle at the current version (sequenced); finish when everyone is."""
        def mark() -> int:
            v = self.seq.version
            self.idle_at[agent] = v
            if self._all_idle(v):
                self.finished = True
            return v
        return await self.observe(agent, mark)

    async def agent_loop(self, agent: str, role: str, accept: list[str]) -> None:
        while not self.finished:
            r = await self.mcp(agent, "next_step", {"lease_seconds": LEASE, "accept": accept})
            step = r.structured_content
            if step["action"] == "idle":
                v = await self._go_idle(agent)
                await self.seq.wait_for_change(v, lambda: self.finished)
                continue
            self.idle_at.pop(agent, None)
            self.trace(agent, "gets", f"{step['action']} {step['id']} \"{step.get('text')}\"")
            for n in step.get("notices", []):
                self.trace(agent, "notice", n["text"])
            await self.handle(agent, role, step)

    async def analyst_loop(self) -> None:
        while not self.finished:
            rows = await self.observe("analyst", self._invalid_with_tasks)
            if not rows:
                v = await self._go_idle("analyst")
                await self.seq.wait_for_change(v, lambda: self.finished)
                continue
            self.idle_at.pop("analyst", None)
            self.trace("analyst", "gets", "replan " + ", ".join(r["id"] for r in rows))
            prompt = await self.observe("analyst", lambda: self._replan_prompt(rows))
            self.run.log.append({"phase": "after_change", "agent": "analyst", "action": "replan",
                                 "id": ",".join(self.run.keys(r["id"] for r in rows))})
            outcome = await self.turn("analyst", "analyst", prompt, "replan",
                                      lambda: "ok" if not self._invalid_with_tasks() else "open")
            if outcome != "ok":
                raise AgentFailure("analyst did not re-plan the invalid decisions")

            def report() -> None:
                for r in self.rx.store.q("MATCH (n:Decision)-[:SUPERSEDES]->(o:Decision) "
                                         "RETURN n.id AS n, n.text AS t, o.id AS o"):
                    self.run.say(f"8. Analyst re-plans: {r['n']} \"{r['t']}\" supersedes {self.run.key(r['o'])}")
            await self.observe("analyst", report)

    async def phase(self) -> None:
        self.finished = False
        self.idle_at.clear()
        # a TaskGroup cancels the other agents as soon as one fails (e.g. a replay mismatch),
        # instead of leaving them waiting for a turn that will never come
        async with asyncio.TaskGroup() as tg:
            for a, r, acc in ROSTER:
                tg.create_task(self.agent_loop(a, r, acc))
            tg.create_task(self.analyst_loop())


def _summary(name: str, args: dict, out: str, err: bool) -> str:
    """One line for the trace: the call and the gist of its result."""
    shown = {k: v for k, v in args.items() if k not in ("agent",)}
    call = f"{name}(" + ", ".join(f"{k}={json.dumps(v)[:48]}" for k, v in shown.items()) + ")"
    if err:
        return f"{call} -> error: {out[:90]}"
    if name == "read_file":
        return f"{call} -> {len(out.splitlines())} lines"
    try:
        data = json.loads(out)
    except ValueError:
        return call
    gist = []
    for k in ("id", "status", "invalidated", "reopened", "cleared"):
        if isinstance(data, dict) and data.get(k):
            gist.append(f"{k} {data[k]}")
    for n in (data.get("notices") or []) if isinstance(data, dict) else []:
        gist.append(f"NOTICE {n['kind']}")
    return f"{call} -> {', '.join(gist) or 'ok'}"


async def _serve(rx, port: int):
    """Serve the live viewer (and the MCP endpoint) for this run's store, in this event loop."""
    import uvicorn

    app = build_server(rx).streamable_http_app()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    task = asyncio.create_task(server.serve())
    for _ in range(100):
        if server.started:
            break
        await asyncio.sleep(0.05)
    task.server = server  # type: ignore[attr-defined]
    return task


def _first_cause(group: BaseExceptionGroup) -> BaseException:
    for e in group.exceptions:
        if isinstance(e, BaseExceptionGroup):
            return _first_cause(e)
        return e
    return group


async def run_agents(llm: LLM, scenario_path: Path | None = None, workdir: Path | None = None,
                     say: Callable[[str], None] = print, order_path: Path | None = None,
                     replay_order: bool = False, trace: Callable[[str, str, str], None] | None = None,
                     serve_port: int | None = None, pause: float = 0.0,
                     on_ready: Callable[[str], None] | None = None,
                     after_run: Callable[[dict], Awaitable[None]] | None = None) -> dict[str, Any]:
    """Run the scenario with model-driven agents in parallel.

    ``order_path``: where the interleaving is written (recording) or read (``replay_order``).
    ``trace(agent, kind, text)`` is called for everything an agent is handed, says and does.
    ``serve_port`` serves the live graph viewer for this run's store while it runs;
    ``after_run(result)`` is awaited before the server stops (e.g. to keep it open until Ctrl+C).
    ``pause`` seconds are inserted around the world change so a live viewer can follow.
    Returns the same result shape as demo.run_scenario.
    """
    import tempfile

    scenario = demo.load_scenario(scenario_path or demo.DEMO_DIR / "scenario.yaml")
    workdir = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="plumbline-agents-"))
    demo.prepare_workdir(scenario, workdir)
    store = workdir / "plumbline-demo.rl"
    if store.exists():
        store.unlink()
    order = json.loads(Path(order_path).read_text()) if replay_order and order_path else None
    clock = demo.SimClock()
    rx = demo.Plumbline(str(store), root=workdir, clock=clock)
    run = demo.Run(scenario, workdir, rx, clock, say)
    server_task = None
    try:
        demo.build(run)
        say("   (graph seeded from the scenario; every judgment below is made by the model: "
            f"{llm.name}; agents run in parallel)")
        first = rx.riskiest(1)
        riskiest_first = run.key(first[0]["id"]) if first else None
        say(f"3. Agents work via next_step. riskiest() ranks {riskiest_first} first.")
        try:
            if serve_port:
                server_task = await _serve(rx, serve_port)
                if on_ready:
                    on_ready(f"http://127.0.0.1:{serve_port}/viewer")
                await asyncio.sleep(pause)
            async with Client(build_server(rx)) as client:
                seqs = {"initial": Sequencer(order["initial"] if order else None),
                        "after_change": Sequencer(order["after_change"] if order else None)}
                swarm = Swarm(run, llm, client, seqs["initial"], trace)
                await swarm.load_tools()
                await swarm.phase()
                done = sum(1 for k in scenario["tasks"] if rx.get(run.ids[k])["status"] == "done")
                say(f"   {done}/{len(scenario['tasks'])} tasks done")
                await asyncio.sleep(pause)
                ch = demo.apply_change(run)
                swarm.marker = ch["marker"]
                await asyncio.sleep(pause)
                swarm.after_change = True
                swarm.seq = seqs["after_change"]
                await swarm.phase()
        except BaseExceptionGroup as group:  # the MCP client's task group wraps our errors
            raise _first_cause(group) from group
        if order_path and not replay_order:
            Path(order_path).write_text(json.dumps({k: s.order for k, s in seqs.items()}))
        result = demo.collect(run, ch["marker"], ch["check"], riskiest_first)
        if result["reopened"]:
            first = run.ids[result["reopened"][0]]
            result["why_at_reopen"] = demo.path_to_source(run, first)
            say(f"9. why({result['reopened'][0]}) at the moment it reopened: "
                f"{' -> '.join(result['why_at_reopen'])}")
        else:
            result["why_at_reopen"] = []
        result["store"] = str(store)
        result["fingerprint"] = rx.store.fingerprint()
        result["log"] = run.log
        result["ids"] = {k: v for k, v in run.ids.items() if not k.startswith("__")}
        result["stats"] = swarm.stats.as_dict()
        result["model"] = llm.name
        result["order"] = {k: s.order for k, s in seqs.items()}
        tdir = workdir / "transcripts"
        tdir.mkdir(exist_ok=True)
        (tdir / "transcripts.json").write_text(json.dumps(swarm.transcripts, indent=1, default=str))
        if after_run:
            await after_run(result)
        return result
    finally:
        if server_task is not None:
            server_task.server.should_exit = True
            await server_task
        rx.close()
