"""Plumbline MCP server: the only process that opens the store.

Solo mode: ``plumbline serve-mcp`` (stdio, one client, e.g. Claude Code or Cursor).
Swarm mode: ``plumbline serve-mcp --transport http`` (streamable HTTP on
127.0.0.1, any number of agents share one graph). In both modes this process
is the single writer, which Relate requires for a ``.rl`` file.

Every tool returns JSON with ids, so agents can chain calls without parsing prose.
Engine errors (unknown id, refused claim, ...) come back as MCP tool errors.
"""
from __future__ import annotations

import json
import re
import sys
from typing import Any

import functools
import inspect

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from . import guard
from .core import ACTIONS, DEFAULT_LEASE, Plumbline, PlumblineError

INSTRUCTIONS = """\
Plumbline is memory that knows when it is stale. Use it like this:

- When you learn something, call `remember` with the files/urls it came from. Facts without sources cannot go stale.
- At the start of a session, call `check`. Anything it reports as stale must be re-read before you rely on it.
- `recall` returns facts with a status. Never present a STALE, CONTRADICTED or SUPERSEDED fact as true: re-check it.
- After re-reading a source, call `verify(id, still_true)`. If a new fact disproves an assumption, call `contradict`.
- In a team, call `next_step(agent)` and do exactly what it returns (it claims the item for you), then
  `complete` tasks or `verify` assumptions. Repeat until it says idle.
- Pass `affects` (files or patterns) to `assume`, `decide` and `add_task`, or call `affects(id, files)`. Edits to
  those files can then be refused while what they depend on is weak. When that happens, check it; do not work around it.
- `why(id)` explains what something rests on and how it changed.
- Before trying an approach, `recall(query, kinds=["Lesson"])`; when one fails, record it with `lesson`.
- When you are stuck on something only someone else can settle, `ask` (with `blocks` for the tasks it holds up).
  `questions` lists what is open; `answer` it with a fact. At the end of your work, `handoff` a summary;
  at the start, read `handoffs`.
- Pass `confidence` (0 to 1) to `remember` and `verify` when you are not sure; others can see it in `recall`.
- Pass your `agent` name on every call: your claims stay alive while you work, and notices
  (e.g. "the task you hold was reopened: stop") arrive in the result. Act on them.
- `next_step` returns the item with its context (why it is up, sources to read, notes from other
  agents, previous output for a redo). Use `note` to tell other agents what they need to know.
"""

# Tools that cannot change which files are guarded.
NO_GUARD_CHANGE = {"recall", "why", "riskiest", "next_step", "claim", "release", "note", "notices", "status", "audit",
                   "query", "questions", "ask", "dismiss_question", "handoff", "handoffs"}

_WRITE = re.compile(r"\b(CREATE|MERGE|SET|DELETE|DETACH|REMOVE|DROP|LOAD|CALL|FOREACH|ALTER|GRANT)\b", re.I)


def _header_agent(ctx: Any) -> str | None:
    try:
        request = ctx.request_context.request if ctx is not None else None
    except Exception:  # no request context (in-process or stdio)
        return None
    headers = getattr(request, "headers", None)
    return headers.get("x-plumbline-agent") if headers is not None else None


def build_server(rx: Plumbline) -> MCPServer:
    mcp = MCPServer("plumbline", instructions=INSTRUCTIONS, version="0.1.0")

    def tool(fn):
        """Register ``fn`` as an MCP tool.

        Every tool accepts ``agent`` (added here when the function has none). When it is
        known, the agent's claims are renewed (heartbeat) and its unread notices are attached
        to the result. Over HTTP, a request header ``X-Plumbline-Agent`` binds the connection to
        one agent: the tool then acts as that agent and refuses another name.
        Engine errors reach the agent as readable tool errors.
        """
        sig = inspect.signature(fn, eval_str=True)  # real types: this module uses string annotations
        takes_agent = "agent" in sig.parameters
        params = list(sig.parameters.values())
        if not takes_agent:
            params.append(inspect.Parameter("agent", inspect.Parameter.KEYWORD_ONLY, default=None,
                                            annotation=str | None))
        params.append(inspect.Parameter("ctx", inspect.Parameter.KEYWORD_ONLY, default=None, annotation=Context))

        @functools.wraps(fn)
        def guarded(*args, ctx: Context | None = None, **kwargs):
            bound = _header_agent(ctx)
            agent = kwargs.get("agent")
            if bound:
                if agent and agent != bound:
                    raise ToolError(f"this connection acts as agent {bound!r}, not {agent!r}")
                agent = kwargs["agent"] = bound
            if not takes_agent:
                kwargs.pop("agent", None)
            try:
                result = fn(*args, **kwargs)
            except (PlumblineError, ValueError) as e:
                raise ToolError(str(e)) from e
            if fn.__name__ not in NO_GUARD_CHANGE:
                guard.refresh(rx)
            if agent:
                rx.heartbeat(agent)
                if isinstance(result, dict) and "notices" not in result:
                    unread = rx.notices(agent)
                    if unread:
                        result["notices"] = unread
            return result

        guarded.__signature__ = sig.replace(parameters=params)
        guarded.__annotations__ = {**{p.name: p.annotation for p in params},
                                   "return": sig.return_annotation}
        mcp.tool()(guarded)
        return fn

    guard.refresh(rx)

    # ------------------------------------------------------------------ memory
    def sources_of(files, urls, user, derived_from, origin=None, quote=None, symbol=None) -> list:
        if (quote or symbol) and len(files or []) + len(urls or []) != 1:
            raise ToolError("quote and symbol need exactly one file or url")
        if symbol and urls:
            raise ToolError("symbol needs a Python file")
        return [rx.file(f, origin, quote, symbol) for f in files or []] + \
            [rx.url(u, origin, quote) for u in urls or []] + \
            [rx.user(t) for t in user or []] + list(derived_from or [])

    @tool
    def remember(text: str, files: list[str] | None = None, urls: list[str] | None = None,
                 user: list[str] | None = None, derived_from: list[str] | None = None,
                 agent: str | None = None, confidence: float | None = None,
                 origin: str | None = None, quote: str | None = None,
                 symbol: str | None = None) -> dict[str, Any]:
        """Store a fact with the sources it rests on.

        files: paths relative to the project root; urls: http(s) pages; user: statements the user made;
        derived_from: ids of facts this one was inferred from. The same text from the same sources
        returns the existing fact. Pass your agent name so others can see who wrote it, and confidence
        (0 to 1) when you are not sure. If the files or urls only repeat something published elsewhere
        (a press release, a paper), pass origin: its DOI, URL or name. Sources with one origin count as
        one line of evidence.

        With one file or url, say which part the fact rests on, so edits elsewhere do not make it stale:
        quote (the exact words, enough to carry the meaning) or symbol (a function, class or constant in a
        Python file, e.g. "Session.refresh").
        """
        return {"id": rx.remember(text, sources_of(files, urls, user, derived_from, origin, quote, symbol), agent, confidence=confidence)}

    @tool
    def lesson(tried: str, outcome: str, files: list[str] | None = None, urls: list[str] | None = None,
               user: list[str] | None = None, derived_from: list[str] | None = None,
               agent: str | None = None, confidence: float | None = None) -> dict[str, Any]:
        """Record a dead end: what you tried and why it failed, with the sources that explain why.
        Search them before trying something: recall(query, kinds=["Lesson"]). When a source changes the
        lesson goes stale: re-check whether the dead end is still one."""
        return {"id": rx.lesson(tried, outcome, sources_of(files, urls, user, derived_from), agent, confidence)}

    @tool
    def recall(query: str, limit: int = 5, kinds: list[str] | None = None) -> dict[str, Any]:
        """Search facts, assumptions and decisions (kinds narrows it; add "Task" or "Note" to search
        those too). Every result carries its kind, status and what it rests on; anything not safe to
        use carries a warning."""
        return {"results": rx.recall(query, limit, kinds)}

    @tool
    def check() -> dict[str, Any]:
        """Re-hash every file/url source. Changed sources mark dependent memory stale and work at risk."""
        return rx.check()

    @tool
    def verify(id: str, still_true: bool, note: str = "", agent: str | None = None,
               confidence: float | None = None) -> dict[str, Any]:
        """Report a re-check of a fact or assumption. still_true=false contradicts it and spreads.
        Pass your agent name (recorded as who verified it, and when) and confidence (0 to 1)."""
        return rx.verify(id, still_true, note, agent, confidence)

    @tool
    def why(id: str, history_limit: int = 20) -> dict[str, Any]:
        """Dependency chain of a node down to its sources, plus its most recent changes
        (history_limit, newest first; history_total says how many exist)."""
        return rx.why(id, history_limit)

    # ------------------------------------------------------------ coordination
    @tool
    def assume(text: str, supported_by: list[str] | None = None,
               affects: list[str] | None = None) -> dict[str, Any]:
        """Record an assumption supported by fact ids. affects: files that depend on it."""
        return {"id": rx.assume(text, supported_by or [], affects)}

    @tool
    def affects(id: str, files: list[str]) -> dict[str, Any]:
        """Say which files depend on a fact, assumption, decision or task: paths or patterns relative to the
        project root ("src/auth.py", "src/auth/", "src/**/*.sql"). Replaces the earlier list; [] clears it."""
        return rx.affects(id, files)

    @tool
    def decide(text: str, rests_on: list[str], supersedes: str | None = None, rationale: str | None = None,
               alternatives: list[str] | None = None, affects: list[str] | None = None) -> dict[str, Any]:
        """Record a decision resting on assumption/decision ids; optionally replace an invalid decision.
        Say why (rationale) and what you rejected (alternatives, e.g. "Graphly: no free tier").
        affects: files that depend on it (a replacement keeps the old decision's files unless you pass some)."""
        return {"id": rx.decide(text, rests_on, supersedes, rationale, alternatives, affects)}

    @tool
    def add_task(text: str, implements: str, depends_on: list[str] | None = None,
                 affects: list[str] | None = None) -> dict[str, Any]:
        """Add a task implementing a decision, optionally after other tasks. affects: the files it will change."""
        return {"id": rx.add_task(text, implements, depends_on or [], affects)}

    @tool
    def contradict(fact: str, assumption: str) -> dict[str, Any]:
        """A fact disproves an assumption: dependent decisions become invalid, done work reopens."""
        return rx.contradict(fact, assumption)

    @tool
    def next_step(agent: str, lease_seconds: float = DEFAULT_LEASE,
                  accept: list[str] | None = None) -> dict[str, Any]:
        """The one thing this agent should do now; the item is claimed for it.

        action is redo_task, verify, do_task or idle. accept limits the actions
        (any of redo_task, verify, do_task).
        """
        return rx.next_step(agent, lease_seconds, accept)

    @tool
    def claim(agent: str, id: str, lease_seconds: float = DEFAULT_LEASE) -> dict[str, Any]:
        """Claim a task or re-check. Exactly one agent can hold it until the lease expires."""
        return rx.claim(agent, id, lease_seconds)

    @tool
    def release(agent: str, id: str, note: str = "") -> dict[str, Any]:
        """Give up a claim. A note (e.g. partial progress) is shown to whoever picks it up next."""
        return rx.release(agent, id, note)

    @tool
    def note(agent: str, about: str, text: str) -> dict[str, Any]:
        """Leave a note on any node for the agents working on it or on what rests on it
        (e.g. the Researcher tells the Analyst what a changed source now says)."""
        return rx.note(agent, about, text)

    @tool
    def notices(agent: str) -> dict[str, Any]:
        """Unread notices for this agent (e.g. a task you hold was reopened: stop working on it)."""
        return {"notices": rx.notices(agent)}

    @tool
    def complete(agent: str, task: str, outputs: list[str] | None = None) -> dict[str, Any]:
        """Finish a claimed task. Each output is stored as a fact sourced from the task."""
        return rx.complete(agent, task, outputs or [])

    # ------------------------------------------------- questions and handoffs
    @tool
    def ask(text: str, about: list[str] | None = None, blocks: list[str] | None = None,
            agent: str | None = None) -> dict[str, Any]:
        """Record an open question. blocks: task ids nobody should start until it is answered."""
        return {"id": rx.ask(text, about or [], blocks or [], agent)}

    @tool
    def answer(question: str, text: str | None = None, fact: str | None = None, files: list[str] | None = None,
               urls: list[str] | None = None, user: list[str] | None = None, agent: str | None = None) -> dict[str, Any]:
        """Answer a question with a new fact (text, and the files/urls/user statements it comes from) or an
        existing fact id. Tasks it blocked are released (see "unblocked")."""
        return rx.answer(question, text, fact, sources_of(files, urls, user, None), agent)

    @tool
    def dismiss_question(question: str, reason: str = "", agent: str | None = None) -> dict[str, Any]:
        """Close a question that no longer matters; tasks it blocked are released."""
        return rx.dismiss_question(question, reason, agent)

    @tool
    def questions(status: str | None = "open") -> dict[str, Any]:
        """Questions with what they are about and which tasks they block. status: open (default),
        answered, dropped."""
        return {"results": rx.questions(status)}

    @tool
    def handoff(agent: str, summary: str, about: list[str] | None = None) -> dict[str, Any]:
        """Leave a summary for the next agent: where things stand, what is half done, what to do next."""
        return {"id": rx.handoff(agent, summary, about or [])}

    @tool
    def handoffs(limit: int = 3) -> dict[str, Any]:
        """The latest handoff summaries, newest first. Read these at the start of a session."""
        return {"results": rx.handoffs(limit)}

    @tool
    def forget(id: str) -> dict[str, Any]:
        """Erase a fact, note, question or handoff for good (e.g. it contains a secret). What rested on a fact goes stale.
        To mark a fact wrong instead, use verify(id, still_true=false)."""
        return rx.forget(id)

    @tool
    def retitle(id: str, text: str) -> dict[str, Any]:
        """Re-word a task/decision/assumption/fact (a re-plan, a typo); logged in its history.
        It does not re-check anything."""
        return rx.retitle(id, text)

    @tool
    def riskiest(n: int = 5) -> dict[str, Any]:
        """Unchecked assumptions ranked by how much depends on them."""
        return {"results": rx.riskiest(n)}

    @tool
    def status() -> dict[str, Any]:
        """Node counts by status and tasks currently at risk."""
        return rx.status()

    @tool
    def audit() -> dict[str, Any]:
        """Read-only health report: stale/contradicted/superseded beliefs, invalid decisions,
        live work still resting on a superseded decision, at-risk tasks and missing sources."""
        return rx.audit()

    @tool
    def query(cypher: str, parameters: dict[str, Any] | None = None) -> dict[str, Any]:
        """Run a read-only Cypher query on the Plumbline graph (Relate, Cypher 25). Writes are refused."""
        if _WRITE.search(cypher):
            raise ValueError("query is read-only; use the Plumbline tools to change the graph")
        return {"rows": rx.store.read_query(cypher, **(parameters or {}))}

    # ------------------------------------------------------------------ http
    try:
        from starlette.requests import Request
        from starlette.responses import JSONResponse, Response

        @mcp.custom_route("/export.json", methods=["GET"])
        async def export(request: Request) -> Response:
            return JSONResponse(json.loads(json.dumps(rx.store.export(), default=str)),
                                headers={"Access-Control-Allow-Origin": "*"})

        from starlette.responses import HTMLResponse

        from .viewer import template

        @mcp.custom_route("/viewer", methods=["GET"])
        async def viewer(request: Request) -> Response:
            return HTMLResponse(template())

        @mcp.custom_route("/health", methods=["GET"])
        async def health(request: Request) -> Response:
            return JSONResponse({"ok": True, "store": rx.store.path})
    except ImportError:  # pragma: no cover - starlette ships with mcp
        pass

    return mcp


TOOLS = ("remember", "recall", "check", "verify", "why", "assume", "affects", "decide", "add_task", "contradict",
         "next_step", "claim", "release", "complete", "retitle", "riskiest", "status", "audit", "query", "note", "notices",
         "forget", "lesson", "ask", "answer", "dismiss_question", "questions", "handoff", "handoffs")
assert set(ACTIONS) == {"redo_task", "verify", "do_task"}


def main(args: Any) -> int:
    try:
        rx = Plumbline(args.store, root=args.root)
    except Exception as e:
        if "storage locked" in str(e):
            print(f"plumbline: {args.store} is already held by another process", file=sys.stderr)
            return 5
        raise
    server = build_server(rx)
    try:
        if args.transport == "stdio":
            server.run("stdio")
        else:
            print(f"Plumbline MCP server: http://127.0.0.1:{args.port}/mcp  (store {args.store})", file=sys.stderr)
            print(f"Live graph view: http://127.0.0.1:{args.port}/viewer", file=sys.stderr)
            server.run("streamable-http", host="127.0.0.1", port=args.port)
    finally:
        rx.close()
    return 0
