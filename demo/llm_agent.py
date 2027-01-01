"""A real LLM agent that does the LangGraph 0.6 -> 1.0 upgrade of the demo app, steered by Foreman.

Started from the live dashboard:

    python demo/live.py --open            # then press "Run the LLM agent"

Credentials (first match wins):
    ANTHROPIC_API_KEY                      -> Anthropic API
    CLAUDE_CODE_USE_BEDROCK + AWS_*        -> Anthropic on Bedrock
Model: KEYSTONE_MODEL, else ANTHROPIC_DEFAULT_SONNET_MODEL, else claude-sonnet-4-5.

The agent edits a private copy of the app. It has file tools plus three Keystone tools:
``gate`` (Foreman's route), ``beliefs`` (Keystone's weak support) and ``run_check`` (a real check
that also updates Plumbline). ``write_file`` is refused while the gate says VERIFY, so the gate
steers the agent rather than only decorating a dashboard.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

MAX_TURNS = 30
APP_SRC = Path(__file__).parent / "langgraph_upgrade"

GATE_RULE = """- A project gate (Foreman) decides whether you may edit. Call `gate` before editing. If it says VERIFY,
  run the check it names with `run_check`; edits are refused until the unverified beliefs are checked.
"""
GATE_RULE_NO_HINTS = "- The project has a gate (`gate`) and per-belief checks (`run_check`).\n"

SYSTEM = """You are a senior engineer upgrading a Python app: {goal}.
The 1.0 libraries are already installed under site/ (read-only; langchain 1.0 is included). Your app is
in the working directory: app/ and tests/.

Goal: the app must build and run on 1.0 with no deprecation warnings coming from our code.

Rules:
- Work out what changed by reading the library source in site/ (read_file, search). Do not guess from memory.
{api}
{gate_rule}- `beliefs` shows which of our assumptions Keystone considers weakly supported, and why.
- After editing, run `run_check` for each affected belief and `run_tests`. Do not edit tests to make them pass,
  except where a test constructs something the new API legitimately needs (say so).
- Stop when the gate says STOP/ACT and all checks pass, or when you cannot make progress. Finish with a short
  summary: what you changed, what still fails, and why."""

TOOLS = [
    {"name": "gate", "description": "Ask Foreman what to do next: verify, act, replan or stop, with the reason.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "beliefs", "description": "Keystone's view of our assumptions: severity and independent support.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "run_check", "description": "Run a real check and record it.",
     "input_schema": {"type": "object", "properties": {"check": {"type": "string", "enum": ["react", "cfg", "py"]}},
                      "required": ["check"]}},
    {"name": "api_changes", "description": "The API changes between the old and new library that our code uses.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "list_files", "description": "List files under a directory (relative; 'site/...' is the read-only library).",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
    {"name": "read_file", "description": "Read a file (max ~12 KB; use start_line for more).",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string"}, "start_line": {"type": "integer"}},
                      "required": ["path"]}},
    {"name": "search", "description": "Regex search under app/, tests/ or site/<subdir>. Returns file:line: text.",
     "input_schema": {"type": "object", "properties": {"pattern": {"type": "string"}, "path": {"type": "string"}},
                      "required": ["pattern", "path"]}},
    {"name": "write_file", "description": "Replace a file in app/ or tests/ with new content. Refused while the gate says VERIFY.",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                      "required": ["path", "content"]}},
    {"name": "run_tests", "description": "Run pytest on the app against the 1.0 libraries, deprecations as errors.",
     "input_schema": {"type": "object", "properties": {}}},
]

# Checks that look at the app's own code instead of only at the library.
APP_BUILD_AGENT = """
import warnings
warnings.simplefilter("error", DeprecationWarning)
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from app.agent import build_agent
build_agent(GenericFakeChatModel(messages=iter([])), [])
"""
APP_BUILD_WORKFLOW = """
import warnings
warnings.simplefilter("error", DeprecationWarning)
from app.agent import build_workflow
from typing_extensions import TypedDict
class S(TypedDict): x: int
class C(TypedDict): k: str
build_workflow(S, C)
"""


def load_env(path: Path | None = None) -> None:
    """Read KEY=VALUE lines from the repo's .env file. Values in the file win over the shell."""
    path = path or Path(__file__).resolve().parents[1] / ".env"
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if value:
            os.environ[key.strip()] = value


def make_client():
    import anthropic

    load_env()
    if os.environ.get("ANTHROPIC_API_KEY"):
        return anthropic.Anthropic()
    if os.environ.get("CLAUDE_CODE_USE_BEDROCK"):
        # A Bedrock VPC endpoint is reached directly; the shell's HTTP(S)_PROXY would answer 502 (same as proxies={} in botocore).
        return anthropic.AnthropicBedrock(http_client=anthropic.DefaultHttpxClient(trust_env=False))
    raise RuntimeError("Set ANTHROPIC_API_KEY or CLAUDE_CODE_USE_BEDROCK with AWS credentials (see .env.example).")


def model_name() -> str:
    load_env()
    name = os.environ.get("KEYSTONE_MODEL") or os.environ.get("ANTHROPIC_DEFAULT_SONNET_MODEL") or "claude-sonnet-4-5"
    return re.sub(r"\[.*\]$", "", name)


class Workspace:
    """The agent's sandbox: a private copy of the app, with the libraries readable next to it."""

    def __init__(self, root: Path, site: Path, app_src: Path = APP_SRC) -> None:
        # Resolved, because resolve() compares with resolved paths: on macOS the temp folder is a symlink.
        self.work, self.site = root.resolve() / "work", site.resolve()
        shutil.rmtree(self.work, ignore_errors=True)
        for part in ("app", "tests"):
            shutil.copytree(app_src / part, self.work / part, ignore=shutil.ignore_patterns("__pycache__"))

    def resolve(self, rel: str, write: bool = False) -> Path:
        rel = rel.strip().lstrip("/")
        base, sub = (self.site, rel[5:]) if rel.startswith("site/") or rel == "site" else (self.work, rel)
        p = (base / sub).resolve()
        if base.resolve() not in p.parents and p != base.resolve():
            raise ValueError("path escapes the workspace")
        if write and (base is self.site or p.suffix != ".py" or p.relative_to(self.work).parts[0] not in ("app", "tests")):
            raise ValueError("only .py files under app/ and tests/ are writable")
        return p

    def env(self) -> dict:
        env = dict(os.environ)
        env["PYTHONPATH"] = f"{self.site}{os.pathsep}{self.work}"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return env

    def snippet(self, code: str) -> tuple[bool, str]:
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=self.work,
                           env=self.env(), timeout=120)
        if p.returncode == 0:
            return True, "works"
        return False, (p.stderr.strip().splitlines() or ["failed"])[-1].split(": ", 1)[-1][:160]


def tool_result(live, ws: Workspace, name: str, args: dict) -> str:
    if name == "api_changes":
        return getattr(live, "api_changes", "") or "not available for this run"
    if name == "gate":
        d = live.gov.decide("goal")
        return f"route={d.route.upper()} reason={d.reason} check={getattr(d, 'check', None)} blocked={d.blocked_actions}"
    if name == "beliefs":
        return "\n".join(f"{s.node} [{s.severity}] {s.citations} citation(s) -> {s.lines} independent line(s): {s.text}"
                         for s in live.signals) or "no weak beliefs"
    if name == "run_check":
        ok = live.run_check(args["check"], "llm")
        return f"{'PASS' if ok else 'FAIL'}: {live.results[-1]['why']}"
    if name == "list_files":
        p = ws.resolve(args["path"] or ".")
        rows = sorted(str(q.relative_to(p)) + ("/" if q.is_dir() else "") for q in p.iterdir()
                      if q.name != "__pycache__")
        return "\n".join(rows[:200]) or "(empty)"
    if name == "read_file":
        lines = ws.resolve(args["path"]).read_text().splitlines()
        start = max(int(args.get("start_line") or 1), 1)
        out, size = [], 0
        for i, line in enumerate(lines[start - 1:], start):
            size += len(line) + 1
            if size > 12000:
                out.append(f"... truncated; continue at start_line={i}")
                break
            out.append(f"{i}: {line}")
        return "\n".join(out)
    if name == "search":
        rx, hits = re.compile(args["pattern"]), []
        for f in sorted(ws.resolve(args["path"]).rglob("*.py")):
            for i, line in enumerate(f.read_text(errors="ignore").splitlines(), 1):
                if rx.search(line):
                    root = ws.site if ws.site in f.parents else ws.work
                    hits.append(f"{'site/' if root is ws.site else ''}{f.relative_to(root)}:{i}: {line.strip()[:160]}")
        return "\n".join(hits[:60]) or "no matches"
    if name == "write_file":
        route = live.gov.decide("goal").route
        if route == "verify":
            d = live.gov.decide("goal")
            live.log("foreman", f"Gate refused a write to {args['path']}: VERIFY, {d.reason}")
            return f"REFUSED: the gate says VERIFY ({d.reason}). Run the check first with run_check."
        p = ws.resolve(args["path"], write=True)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(args["content"])
        live.log("agent", f"llm wrote {p.relative_to(ws.work)}")
        return f"wrote {p.relative_to(ws.work)}"
    if name == "run_tests":
        p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider",
                            "-W", "error::DeprecationWarning", "-W", "ignore:AgentStatePydantic:DeprecationWarning", "tests"],
                           capture_output=True, text=True, cwd=ws.work, env=ws.env(), timeout=180)
        return (p.stdout + p.stderr)[-2500:]
    raise ValueError(f"unknown tool {name}")


def run(live, client=None, model: str | None = None, max_turns: int = MAX_TURNS, no_hints: bool = False) -> str:
    """Drive the tool loop. ``live`` is the demo's Live object; the client is anything shaped like anthropic's."""
    client = client or make_client()
    model = model or model_name()
    ws = live.workspace
    goal = getattr(live, "goal", "LangGraph 0.6 to LangGraph 1.0")
    api = ("- `api_changes` lists what changed in the library that our code uses. Start there; it was computed from the "
           "old and new library source.\n" if getattr(live, "api_changes", "") else "")
    system = SYSTEM.format(goal=goal, api=api, gate_rule=GATE_RULE_NO_HINTS if no_hints else GATE_RULE)
    keys = list(getattr(live, "check_keys", ["react", "cfg", "py"]))
    tools = [dict(t, input_schema={**t["input_schema"], "properties": {"check": {"type": "string", "enum": keys}}})
             if t["name"] == "run_check" else t for t in TOOLS]
    if no_hints:  # the model is not told that writes are refused, so the gate has to say so
        tools = [dict(t, description="Replace a file in app/ or tests/ with new content.")
                 if t["name"] == "write_file" else t for t in tools]
    messages = [{"role": "user", "content": f"Upgrade the app: {goal}. The libraries just changed."}]
    final = ""
    for _ in range(max_turns):
        resp = client.messages.create(model=model, max_tokens=4096, system=system, tools=tools, messages=messages)
        blocks, results = [], []
        for b in resp.content:
            if b.type == "text":
                blocks.append({"type": "text", "text": b.text})
                if b.text.strip():
                    final = b.text.strip()
                    live.log("agent", "llm: " + final[:300])
            elif b.type == "tool_use":
                blocks.append({"type": "tool_use", "id": b.id, "name": b.name, "input": b.input})
                live.log("agent", f"llm calls {b.name}({', '.join(f'{k}={str(v)[:40]!r}' for k, v in b.input.items() if k != 'content')})")
                try:
                    out = tool_result(live, ws, b.name, b.input)
                except Exception as exc:
                    out = f"ERROR: {exc}"
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": out})
        messages.append({"role": "assistant", "content": blocks})
        if not results:
            break
        messages.append({"role": "user", "content": results})
    else:
        live.log("error", f"llm agent stopped after {max_turns} turns")
    return final
