"""MCP integration (FR-I3, NFR-5): every tool through a real MCP client."""
import asyncio
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request

import pytest
from mcp import Client, StdioServerParameters

from plumbline import Plumbline
from plumbline.mcp_server import TOOLS, build_server
from tests.conftest import FakeClock


def run(coro):
    return asyncio.run(coro)


async def call(client, name, **args):
    r = await client.call_tool(name, args)
    if r.is_error:
        raise RuntimeError(r.content[0].text)
    return r.structured_content


LAST = [None]


# The same sequence of operations, as (mcp tool, args, python call).
def script(tmp):
    (tmp / "lic.md").write_text("Apache-2.0")
    return [
        ("remember", {"text": "DBX is Apache-2.0", "files": ["lic.md"]},
         lambda rx: {"id": rx.remember("DBX is Apache-2.0", [rx.file("lic.md")])}),
        ("remember", {"text": "User wants OSS", "user": ["only OSS please"]},
         lambda rx: {"id": rx.remember("User wants OSS", [rx.user("only OSS please")])}),
        ("assume", {"text": "DBX stays OSS", "supported_by": ["f-1", "f-3"]},
         lambda rx: {"id": rx.assume("DBX stays OSS", ["f-1", "f-3"])}),
        ("decide", {"text": "Use DBX", "rests_on": ["a-5"]},
         lambda rx: {"id": rx.decide("Use DBX", ["a-5"])}),
        ("add_task", {"text": "Config", "implements": "d-6"},
         lambda rx: {"id": rx.add_task("Config", "d-6")}),
        ("add_task", {"text": "Migrate", "implements": "d-6", "depends_on": ["t-7"]},
         lambda rx: {"id": rx.add_task("Migrate", "d-6", ["t-7"])}),
        ("riskiest", {"n": 3}, lambda rx: {"results": rx.riskiest(3)}),
        ("next_step", {"agent": "r"}, lambda rx: rx.next_step("r")),
        ("verify", {"id": "a-5", "still_true": True}, lambda rx: rx.verify("a-5", True)),
        ("next_step", {"agent": "w", "accept": ["do_task"]}, lambda rx: rx.next_step("w", accept=["do_task"])),
        ("claim", {"agent": "x", "id": "t-7"}, lambda rx: rx.claim("x", "t-7")),
        ("complete", {"agent": "w", "task": "t-7", "outputs": ["values.yaml"]},
         lambda rx: rx.complete("w", "t-7", ["values.yaml"])),
        ("recall", {"query": "DBX"}, lambda rx: {"results": rx.recall("DBX")}),
        ("status", {}, lambda rx: rx.status()),
        ("audit", {}, lambda rx: rx.audit()),
        ("check", {}, lambda rx: rx.check()),
        ("remember", {"text": "DBX went BSL", "user": ["blog"]},
         lambda rx: {"id": rx.remember("DBX went BSL", [rx.user("blog")])}),
        # "$last" is replaced by the id the previous step returned
        ("contradict", {"fact": "$last", "assumption": "a-5"}, lambda rx: rx.contradict(LAST[0], "a-5")),
        ("retitle", {"id": "t-7", "text": "Config v2"}, lambda rx: rx.retitle("t-7", "Config v2")),
        ("why", {"id": "t-7"}, lambda rx: rx.why("t-7")),
        ("claim", {"agent": "w", "id": "t-7"}, lambda rx: rx.claim("w", "t-7")),
        ("release", {"agent": "w", "id": "t-7", "note": "half done"},
         lambda rx: rx.release("w", "t-7", "half done")),
        ("note", {"agent": "r", "about": "a-5", "text": "license changed"},
         lambda rx: rx.note("r", "a-5", "license changed")),
        ("notices", {"agent": "nobody"}, lambda rx: {"notices": rx.notices("nobody")}),
        ("lesson", {"tried": "pip install foo", "outcome": "needs a C compiler", "user": ["ci log"],
                    "agent": "w", "confidence": 0.7},
         lambda rx: {"id": rx.lesson("pip install foo", "needs a C compiler", [rx.user("ci log")], "w", 0.7)}),
        ("ask", {"text": "Which region?", "about": ["a-5"], "blocks": ["t-8"], "agent": "w"},
         lambda rx: {"id": rx.ask("Which region?", ["a-5"], ["t-8"], "w")}),
        ("answer", {"question": "$last", "text": "eu-west", "user": ["the user said so"], "agent": "r"},
         lambda rx: rx.answer(LAST[0], "eu-west", None, [rx.user("the user said so")], "r")),
        ("questions", {"status": "answered"}, lambda rx: {"results": rx.questions("answered")}),
        ("handoff", {"agent": "w", "summary": "config done, migration half done", "about": ["t-8"]},
         lambda rx: {"id": rx.handoff("w", "config done, migration half done", ["t-8"])}),
        ("handoffs", {"limit": 2}, lambda rx: {"results": rx.handoffs(2)}),
        ("ask", {"text": "Obsolete?"}, lambda rx: {"id": rx.ask("Obsolete?")}),
        ("dismiss_question", {"question": "$last", "reason": "moot", "agent": "r"},
         lambda rx: rx.dismiss_question(LAST[0], "moot", "r")),
        ("decide", {"text": "Use eu-west", "rests_on": ["a-5"], "rationale": "data residency",
                    "alternatives": ["us-east: latency"]},
         lambda rx: {"id": rx.decide("Use eu-west", ["a-5"], None, "data residency", ["us-east: latency"])}),
        ("affects", {"id": "t-8", "files": ["src/db/"]}, lambda rx: rx.affects("t-8", ["src/db/"])),
        ("forget", {"id": "f-3"}, lambda rx: rx.forget("f-3")),
        ("query", {"cypher": "MATCH (t:Task) RETURN t.id AS id, t.status AS s ORDER BY id"},
         lambda rx: {"rows": rx.store.read_query("MATCH (t:Task) RETURN t.id AS id, t.status AS s ORDER BY id")}),
    ]


def test_every_tool_matches_python_api(tmp_path):
    steps = script(tmp_path)
    assert {s[0] for s in steps} == set(TOOLS)
    py = Plumbline(str(tmp_path / "py.rl"), root=tmp_path, clock=FakeClock())
    srv = Plumbline(str(tmp_path / "srv.rl"), root=tmp_path, clock=FakeClock())

    async def go():
        async with Client(build_server(srv)) as c:
            listed = {t.name for t in (await c.list_tools()).tools}
            assert listed == set(TOOLS)
            for name, args, pycall in steps:
                args = {k: (LAST[0] if v == "$last" else v) for k, v in args.items()}
                got = await call(c, name, **args)
                want = json.loads(json.dumps(pycall(py), default=str))
                assert got == want, name
                LAST[0] = got.get("id") if isinstance(got, dict) else None
    try:
        run(go())
        assert py.store.fingerprint() == srv.store.fingerprint()
    finally:
        py.close()
        srv.close()


def test_errors_are_readable_and_query_is_read_only(tmp_path):
    rx = Plumbline(str(tmp_path / "e.rl"))

    async def go():
        async with Client(build_server(rx)) as c:
            r = await c.call_tool("why", {"id": "f-404"})
            assert r.is_error and "unknown id: f-404" in r.content[0].text
            for stmt in ["CREATE (:X)", "MATCH (n) DETACH DELETE n", "match (n) set n.x = 1"]:
                r = await c.call_tool("query", {"cypher": stmt})
                assert r.is_error and "read-only" in r.content[0].text
            # even a write the keyword filter misses is rolled back
            assert rx.store.read_query("RETURN 1 AS one") == [{"one": 1}]
    try:
        run(go())
        assert rx.store.q("MATCH (n:X) RETURN count(n) AS c")[0]["c"] == 0
    finally:
        rx.close()


def test_stdio_transport(tmp_path):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "plumbline.cli", "--store", str(tmp_path / "s.rl"), "serve-mcp"],
        cwd=str(tmp_path),
    )

    async def go():
        async with Client(params) as c:
            fid = (await call(c, "remember", text="hello", user=["u"]))["id"]
            assert (await call(c, "recall", query="hello"))["results"][0]["id"] == fid
    run(go())


# ----------------------------------------------------------------------- HTTP swarm
def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def http_server(tmp_path):
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "plumbline.cli", "--store", str(tmp_path / "swarm.rl"),
         "serve-mcp", "--transport", "http", "--port", str(port)],
        cwd=tmp_path, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(base + "/health", timeout=0.5)
            break
        except Exception:
            time.sleep(0.1)
    else:
        proc.kill()
        pytest.fail("server did not start: " + proc.stderr.read().decode())
    yield base
    proc.terminate()
    proc.wait(timeout=10)


def test_three_agents_share_one_http_server(http_server):
    url = http_server + "/mcp"
    n_tasks = 12

    async def setup():
        async with Client(url) as c:
            a = (await call(c, "assume", text="the plan holds"))["id"]
            d = (await call(c, "decide", text="go", rests_on=[a]))["id"]
            prev = None
            for i in range(n_tasks):
                deps = [prev] if i % 4 else []   # three independent chains of four
                prev = (await call(c, "add_task", text=f"task {i}", implements=d, depends_on=deps))["id"]

    done_by: dict[str, list[str]] = {}

    async def agent(name):
        done_by[name] = []
        async with Client(url) as c:
            idle = 0
            while idle < 3:
                step = await call(c, "next_step", agent=name, lease_seconds=30)
                if step["action"] == "idle":
                    idle += 1
                    await asyncio.sleep(0.05)
                    continue
                idle = 0
                if step["action"] == "verify":
                    await call(c, "verify", id=step["id"], still_true=True)
                else:
                    await call(c, "complete", agent=name, task=step["id"], outputs=[f"{name} did it"])
                    done_by[name].append(step["id"])

    async def go():
        await setup()
        await asyncio.gather(*(agent(f"agent-{i}") for i in range(3)))
        async with Client(url) as c:
            st = await call(c, "status")
            rows = (await call(c, "query", cypher="MATCH (c:Change {to: 'done'}) RETURN count(c) AS n"))["rows"]
            return st, rows[0]["n"]

    st, done_changes = run(go())
    all_done = [t for ts in done_by.values() for t in ts]
    assert len(all_done) == n_tasks and len(set(all_done)) == n_tasks      # no double work
    assert st["counts"]["Task"] == {"done": n_tasks}
    assert done_changes == n_tasks                                          # no lost or duplicate writes
    assert sum(1 for ts in done_by.values() if ts) >= 2                     # work was actually shared

    page = urllib.request.urlopen(http_server + "/viewer").read().decode()
    assert "<title>Plumbline graph</title>" in page
    export = json.loads(urllib.request.urlopen(http_server + "/export.json").read())
    assert sum(1 for n in export["nodes"] if n["label"] == "Task") == n_tasks


def test_http_header_binds_the_agent(tmp_path):
    """Over HTTP, X-Plumbline-Agent fixes who the connection acts as."""
    rx = Plumbline(str(tmp_path / "id.rl"))
    server = build_server(rx)
    fn = server._tool_manager.get_tool("complete").fn

    class Req:
        headers = {"x-plumbline-agent": "worker-1"}

    class Ctx:
        class request_context:
            request = Req()

    from mcp.server.mcpserver.exceptions import ToolError
    try:
        a = rx.assume("x")
        t = rx.add_task("t", rx.decide("d", [a]))
        rx.claim("worker-1", t)
        with pytest.raises(ToolError, match="acts as agent 'worker-1'"):
            fn(agent="worker-2", task=t, outputs=[], ctx=Ctx())
        assert fn(task=t, outputs=[], ctx=Ctx())["status"] == "done"   # agent filled in from the header
    finally:
        rx.close()


def test_notices_piggyback_on_any_call(tmp_path):
    rx = Plumbline(str(tmp_path / "n.rl"))

    async def go():
        async with Client(build_server(rx)) as c:
            a = (await call(c, "assume", text="DBX stays OSS"))["id"]
            await call(c, "verify", id=a, still_true=True)
            d = (await call(c, "decide", text="Use DBX", rests_on=[a]))["id"]
            t = (await call(c, "add_task", text="Config", implements=d))["id"]
            await call(c, "next_step", agent="w", accept=["do_task"])
            f = (await call(c, "remember", text="DBX is BSL", user=["blog"]))["id"]
            await call(c, "contradict", fact=f, assumption=a)
            seen = await call(c, "recall", query="DBX", agent="w")       # any call by w carries it
            assert seen["notices"][0]["kind"] == "reopened"
            assert (await call(c, "complete", agent="w", task=t, outputs=["x"]))["status"] == "discarded"
    try:
        run(go())
    finally:
        rx.close()
