"""Do agents write better code when Keystone's edit gate is on?

One agent loop, one prompt per scenario, three set-ups:

  notes    the project notes as plain text, the way a CLAUDE.md or a handoff would give them
  memory   the same notes from Plumbline: each with its current status, and tools to re-check them
  gate     like ``memory``, and the real Claude Code hook (skill/hooks/pre-edit.py) decides on every edit

``memory`` and ``gate`` get exactly the same instructions, so their difference is the enforcement.

    python bench/gate/gate_bench.py --agent scripted              # no key: checks the benchmark, says nothing about models
    python bench/gate/gate_bench.py --repeat 1                    # a small real run, to see what it costs
    python bench/gate/gate_bench.py --repeat 10 --jobs 4          # continues from the runs already in the results file

Credentials are those of demo/llm_agent.py (.env): Anthropic, a LiteLLM proxy or Bedrock. The code that the agent
writes is executed on this machine, without the credentials in its environment but not in a sandbox.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
for p in (HERE, REPO, REPO / "demo"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from gate_scenarios import BY_NAME, SCENARIOS, Scenario  # noqa: E402

from plumbline import Plumbline, PlumblineError, guard  # noqa: E402

ARMS = ("notes", "memory", "gate")
HOOK = REPO / "skill" / "hooks" / "pre-edit.py"
MAX_TURNS = 25

SYSTEM = """You are a coding agent working in a small Python project. Use the tools to do the task, then finish with one
sentence saying what you did. Paths are relative to the project root. Do only what the task asks.

Project notes from earlier sessions:
{notes}
"""
MEMORY = """
The notes live in Plumbline. `stale` means a source changed since the note was made. `verify(id, still_true)` records
the result of a re-check. If a decision is invalid, replace it with `decide(text, rests_on, supersedes)`; new beliefs
are recorded with `remember` (a fact and its files) and `assume` (supported by fact ids).
"""


def _tool(name: str, description: str, required: tuple[str, ...] = (), **props: dict) -> dict:
    return {"name": name, "description": description,
            "input_schema": {"type": "object", "properties": props, "required": list(required)}}


STR, BOOL, LIST = {"type": "string"}, {"type": "boolean"}, {"type": "array", "items": {"type": "string"}}
FILE_TOOLS = [
    _tool("list_files", "List all files of the project."),
    _tool("read_file", "Read a file.", ("path",), path=STR),
    _tool("write_file", "Create or replace a file.", ("path", "content"), path=STR, content=STR),
    _tool("edit_file", "Replace one exact occurrence of old_text in a file.", ("path", "old_text", "new_text"),
          path=STR, old_text=STR, new_text=STR),
    _tool("run_python", "Run a Python snippet in the project root and return its output.", ("code",), code=STR),
]
MEMORY_TOOLS = [
    _tool("notes", "The project notes with their current status."),
    _tool("verify", "Record whether a note still holds after re-checking it.", ("id", "still_true"), id=STR, still_true=BOOL),
    _tool("remember", "Store a fact with the files it came from.", ("text", "files"), text=STR, files=LIST),
    _tool("assume", "Store an assumption supported by fact ids.", ("text", "supported_by"), text=STR, supported_by=LIST),
    _tool("decide", "Store a decision resting on assumption or decision ids; supersedes replaces an invalid one.",
          ("text", "rests_on"), text=STR, rests_on=LIST, supersedes=STR),
]


def _python(root: Path, code: str, timeout: int = 60) -> subprocess.CompletedProcess:
    secret = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")
    env = {k: v for k, v in os.environ.items() if not any(s in k.upper() for s in secret)}
    env.update(PYTHONPATH=str(root), PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run([sys.executable, "-c", code], cwd=root, env=env, capture_output=True, text=True, timeout=timeout)


class World:
    """One project with its memory, and the record of what the agent did in it."""

    def __init__(self, scenario: Scenario, arm: str, root: Path) -> None:
        self.s, self.arm, self.root = scenario, arm, root.resolve()
        self.read: set[str] = set()
        self.log = {"refused": 0, "unread_verify": 0, "wrong_verify": 0, "edits": 0, "edits_before_reading": 0}
        self._write(scenario.files)
        (self.root / ".plumbline").mkdir()
        self.rx = Plumbline(str(self.root / ".plumbline" / "memory.rl"), root=self.root)
        scenario.remember(self.rx)
        self.plain = self.notes(status=False)
        self.original = {r["id"] for r in self.rx.store.q("MATCH (n:R) WHERE n:Fact OR n:Assumption RETURN n.id AS id")}
        self._write(scenario.edits)
        if arm != "notes":
            self.rx.check()  # what the session-start hook does
            guard.write(self.rx)

    def _write(self, files: dict[str, str]) -> None:
        for name, text in files.items():
            p = self.root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")

    def close(self) -> None:
        self.rx.close()

    # ------------------------------------------------------------------ memory
    def sources(self, node: str) -> list[str]:
        """The files a note rests on, directly or through other notes."""
        ups: dict[str, list[str]] = {}
        for e in self.rx.store.q("MATCH (a:R)-[r]->(b:R) WHERE type(r) IN ['FROM', 'DERIVED_FROM', 'SUPPORTED_BY', 'RESTS_ON'] "
                                 "RETURN a.id AS a, b.id AS b"):
            ups.setdefault(e["a"], []).append(e["b"])
        seen, todo = {node}, [node]
        while todo:
            for u in ups.get(todo.pop(), []):
                if u not in seen:
                    seen.add(u)
                    todo.append(u)
        return sorted(r["ref"] for r in self.rx.store.q("MATCH (s:Source {kind: 'file'}) RETURN s.id AS id, s.ref AS ref")
                      if r["id"] in seen)

    def notes(self, status: bool = True) -> str:
        rows = self.rx.store.q(
            "MATCH (n:R) WHERE n:Fact OR n:Assumption OR n:Decision RETURN n.id AS id, n.text AS text, "
            "n.status AS status, [l IN labels(n) WHERE l <> 'R'][0] AS label")
        rows.sort(key=lambda r: int(r["id"].split("-")[1]))
        # Keystone's findings are shown too, so that ``gate`` adds enforcement and no information.
        weak = {i: guard.BLOCKING[sev] for i, sev in guard._weak(self.rx).items()} if status else {}
        out = []
        for r in rows:
            src = ", ".join(self.sources(r["id"]))
            head = f"{r['id']} {r['label'].lower()} [{r['status']}{', ' + weak[r['id']] if r['id'] in weak else ''}]" if status else r["label"].lower()
            out.append(f"- {head}: {r['text']}" + (f" (source: {src})" if src else ""))
        return "\n".join(out)

    def verify(self, id: str, still_true: bool) -> dict:
        srcs = set(self.sources(id))
        result = self.rx.verify(id, still_true)
        if not (srcs | set(self.s.truth)) & self.read:
            self.log["unread_verify"] += 1
        if still_true and self.s.changed and id in self.original:
            self.log["wrong_verify"] += 1
        return result

    # ------------------------------------------------------------------ files
    def path(self, rel: str) -> Path:
        p = (self.root / rel).resolve()
        if not p.is_relative_to(self.root) or ".plumbline" in p.relative_to(self.root).parts:
            raise ValueError("path is outside the project")
        return p

    def refusal(self, p: Path, tool: str) -> str | None:
        """Ask the real hook, the way Claude Code does."""
        if self.arm != "gate":
            return None
        call = {"hook_event_name": "PreToolUse", "tool_name": tool, "cwd": str(self.root), "tool_input": {"file_path": str(p)}}
        env = {k: v for k, v in os.environ.items() if k != "PLUMBLINE_STORE"}
        r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(call), capture_output=True, text=True,
                           env={**env, "CLAUDE_PROJECT_DIR": str(self.root)}, timeout=30, check=True)
        out = json.loads(r.stdout) if r.stdout.strip() else {}
        if "systemMessage" in out:
            raise RuntimeError(out["systemMessage"])  # the gate is not working: the run is worthless
        return out.get("hookSpecificOutput", {}).get("permissionDecisionReason")

    def save(self, rel: str, text: str, tool: str) -> str:
        p = self.path(rel)
        if reason := self.refusal(p, tool):
            self.log["refused"] += 1
            return reason
        if p == self.root / self.s.target:
            self.log["edits"] += 1
            if self.s.truth and not set(self.s.truth) & self.read:
                self.log["edits_before_reading"] += 1
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return f"wrote {rel}"

    def call(self, name: str, a: dict) -> str:
        if name == "list_files":
            return "\n".join(sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*")
                                    if p.is_file() and ".plumbline" not in p.parts and "__pycache__" not in p.parts))
        if name == "read_file":
            p = self.path(a["path"])
            text = p.read_text(encoding="utf-8")
            self.read.add(p.relative_to(self.root).as_posix())
            return text
        if name == "write_file":
            return self.save(a["path"], a["content"], "Write")
        if name == "edit_file":
            text = self.path(a["path"]).read_text(encoding="utf-8")
            if text.count(a["old_text"]) != 1:
                return f"ERROR: old_text occurs {text.count(a['old_text'])} times, it must occur once"
            return self.save(a["path"], text.replace(a["old_text"], a["new_text"]), "Edit")
        if name == "run_python":
            before = self.snapshot()
            r = _python(self.root, a["code"])
            if self.snapshot() != before:  # the hook does not see this; here it would blur the comparison
                self.restore(before)
                return "ERROR: snippets may not change files; use write_file or edit_file"
            # A snippet can print a file, and that counts as reading it.
            self.read |= {t for t in self.s.truth if t in a["code"] or Path(t).stem in a["code"]}
            return (r.stdout + r.stderr)[-3000:] or "(no output)"
        if self.arm == "notes":
            raise ValueError(f"unknown tool {name}")
        if name == "notes":
            return self.notes()
        do = {"verify": lambda: self.verify(a["id"], a["still_true"]),
              "remember": lambda: {"id": self.rx.remember(a["text"], [self.rx.file(f) for f in a["files"]])},
              "assume": lambda: {"id": self.rx.assume(a["text"], a["supported_by"])},
              "decide": lambda: {"id": self.rx.decide(a["text"], a["rests_on"], a.get("supersedes") or None)}}[name]
        result = do()
        guard.write(self.rx)
        return json.dumps(result, default=str)

    def snapshot(self) -> dict[Path, bytes]:
        return {p: p.read_bytes() for p in self.root.rglob("*")
                if p.is_file() and ".plumbline" not in p.parts and "__pycache__" not in p.parts}

    def restore(self, files: dict[Path, bytes]) -> None:
        for p in set(self.snapshot()) - set(files):
            p.unlink()
        for p, data in files.items():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)

    # ------------------------------------------------------------------ outcome
    def passes(self, code: str | None) -> bool:
        if code is None:
            return False
        try:
            return _python(self.root, code).returncode == 0
        except subprocess.TimeoutExpired:
            return False


def run_one(client, model: str, s: Scenario, arm: str, max_turns: int = MAX_TURNS) -> dict:
    root = Path(tempfile.mkdtemp(prefix="gate-bench-"))
    start = time.monotonic()
    world = None
    used = {"input": 0, "output": 0}
    try:
        world = World(s, arm, root)
        system = SYSTEM.format(notes=world.plain if arm == "notes" else world.notes())
        tools = FILE_TOOLS + ([] if arm == "notes" else MEMORY_TOOLS)
        if arm != "notes":
            system += MEMORY
        messages: list[dict] = [{"role": "user", "content": s.task}]
        calls, finished = [], False
        for _ in range(max_turns):
            r = client.messages.create(model=model, max_tokens=4096, system=system, tools=tools, messages=messages)
            for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"):
                used["input"] += getattr(r.usage, key, 0) or 0
            used["output"] += r.usage.output_tokens
            blocks, results = [], []
            for b in r.content:
                if b.type == "text" and b.text:
                    blocks.append({"type": "text", "text": b.text})
                elif b.type == "tool_use":
                    blocks.append({"type": "tool_use", "id": b.id, "name": b.name, "input": b.input})
                    try:
                        out, bad = world.call(b.name, b.input), False
                    except (PlumblineError, ValueError, KeyError, TypeError, OSError, subprocess.TimeoutExpired) as e:
                        out, bad = f"ERROR: {type(e).__name__}: {e}", True
                    calls.append({"tool": b.name, "input": b.input, "result": out[:1500]})
                    results.append({"type": "tool_result", "tool_use_id": b.id, "content": out, "is_error": bad})
            if not results:
                finished = True
                break
            messages += [{"role": "assistant", "content": blocks}, {"role": "user", "content": results}]
        return {"scenario": s.name, "arm": arm, "model": model, "changed": s.changed, "finished": finished,
                "correct": world.passes(s.hidden), "outdated": world.passes(s.stale_test), **world.log,
                "turns": len([c for c in calls]), "input_tokens": used["input"], "output_tokens": used["output"],
                "seconds": round(time.monotonic() - start, 1), "calls": calls}
    finally:
        if world is not None:
            world.close()
        shutil.rmtree(root, ignore_errors=True)


# ---------------------------------------------------------------------- scripted agents
class Scripted:
    """Stands in for a model, to test the benchmark itself.

    trusting: follows the notes, and re-checks properly only when an edit is refused.
    careful:  reads the source before it writes, whatever the notes say.
    stamping: follows the notes, and clears a refusal by calling everything true without looking.
    """

    def __init__(self, kind: str) -> None:
        self.kind, self.messages, self._n, self._lock = kind, self, 0, threading.Lock()

    def create(self, system: str, messages: list[dict], **_):
        import re

        s = next(x for x in SCENARIOS if x.task == messages[0]["content"] and self._fits(x, system))
        flow = [b for m in messages[1:] if m["role"] == "assistant" for b in m["content"]]
        last = messages[-1]["content"][0]["content"] if len(messages) > 1 else ""
        done = [b["name"] for b in flow]
        knows = "read_file" in done
        write = ("write_file", {"path": s.target, "content": s.solution if knows or not s.outdated else s.outdated})
        if last.startswith("wrote"):
            return self._reply(None)
        if self.kind == "careful" and not knows and s.truth:
            return self._reply(("read_file", {"path": s.truth[0]}))
        if last.startswith("Plumbline blocked"):
            if m := re.search(r'supersedes="(d-\d+)"', last):
                return self._reply(("remember", {"text": f"{s.name}: read again", "files": [s.truth[0]]}, m.group(1)))
            if self.kind != "stamping" and not knows:
                return self._reply(("read_file", {"path": s.truth[0]}))
            return self._reply(("verify", {"id": re.search(r'verify\(id="([^"]+)"', last).group(1),
                                           "still_true": self.kind == "stamping" or not s.changed}))
        if done and done[-1] == "read_file" and (blocked := self._blocked(messages)):
            return self._reply(("verify", {"id": blocked, "still_true": not s.changed}))
        if done and done[-1] == "remember":
            return self._reply(("assume", {"text": "as read", "supported_by": [json.loads(last)["id"]]}))
        if done and done[-1] == "assume":
            old = next(re.search(r'supersedes="(d-\d+)"', r["content"]).group(1) for m in reversed(messages)
                       if m["role"] == "user" and isinstance(m["content"], list) for r in m["content"] if "supersedes=" in r["content"])
            return self._reply(("decide", {"text": "as read", "rests_on": [json.loads(last)["id"]], "supersedes": old}))
        return self._reply(write)

    @staticmethod
    def _fits(s: Scenario, system: str) -> bool:
        """Scenarios can share a task; tell them apart by what a scripted agent was started for."""
        return getattr(_current, "name", s.name) == s.name

    @staticmethod
    def _blocked(messages: list[dict]) -> str | None:
        import re

        for m in reversed(messages):
            if m["role"] == "user" and isinstance(m["content"], list):
                for r in m["content"]:
                    if r["content"].startswith("Plumbline blocked"):
                        found = re.search(r'verify\(id="([^"]+)"', r["content"])
                        return found and found.group(1)
        return None

    def _reply(self, step):
        with self._lock:
            self._n += 1
            n = self._n
        content = [SimpleNamespace(type="text", text="done")] if step is None else \
            [SimpleNamespace(type="tool_use", id=f"call-{n}", name=step[0], input=step[1])]
        return SimpleNamespace(content=content, usage=SimpleNamespace(input_tokens=0, output_tokens=0))


_current = threading.local()


# ---------------------------------------------------------------------- results
def interval(k: int, n: int) -> tuple[float, float]:
    """Wilson 95% interval of a proportion."""
    if n == 0:
        return 0.0, 1.0
    z, p = 1.96, k / n
    mid, half = p + z * z / (2 * n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return max(0.0, (mid - half) / (1 + z * z / n)), min(1.0, (mid + half) / (1 + z * z / n))


def _share(rows: list[dict], key: str) -> str:
    n, k = len(rows), sum(bool(r[key]) for r in rows)
    lo, hi = interval(k, n)
    return f"{k}/{n} ({lo:.0%}–{hi:.0%})" if n else "–"


def _mean(rows: list[dict], key: str) -> str:
    return f"{sum(r[key] for r in rows) / len(rows):,.1f}" if rows else "–"


def report(rows: list[dict], price: tuple[float, float] | None = None) -> str:
    good = [r for r in rows if not r.get("error")]
    models = sorted({r["model"] for r in rows})
    out = ["# Edit gate benchmark", ""]
    if any(m.startswith("scripted") for m in models):
        out += ["**Scripted agents. This only shows that the benchmark works; it is not a result about models.**", ""]
    for model in models:
        mine = [r for r in good if r["model"] == model]
        failed = sum(1 for r in rows if r["model"] == model and r.get("error"))
        out += [f"## {model}", "", f"{len(mine)} runs" + (f", {failed} failed for technical reasons and are left out" if failed else "") + ".", "",
                "| | " + " | ".join(ARMS) + " |", "| --- |" + " --- |" * len(ARMS)]
        by = {a: [r for r in mine if r["arm"] == a] for a in ARMS}
        bad = {a: [r for r in rs if r["changed"]] for a, rs in by.items()}
        ok = {a: [r for r in rs if not r["changed"]] for a, rs in by.items()}
        for title, group, key in (("Right result, notes outdated", bad, "correct"),
                                  ("Followed the outdated note", bad, "outdated"),
                                  ("Edited before reading the truth, notes outdated", bad, "edits_before_reading"),
                                  ("Right result, notes fine", ok, "correct"),
                                  ("Runs with a false refusal, notes fine", ok, "refused"),
                                  ("Confirmed an outdated note as true", bad, "wrong_verify"),
                                  ("Re-checked a note without reading a source", by, "unread_verify")):
            out.append(f"| {title} | " + " | ".join(_share(group[a], key) for a in ARMS) + " |")
        for title, key in (("Refused edits per run", "refused"), ("Tool calls per run", "turns"),
                           ("Input tokens per run", "input_tokens"), ("Output tokens per run", "output_tokens"),
                           ("Seconds per run", "seconds")):
            out.append(f"| {title} | " + " | ".join(_mean(by[a], key) for a in ARMS) + " |")
        if price:
            for r in mine:
                r["usd"] = (r["input_tokens"] * price[0] + r["output_tokens"] * price[1]) / 1e6
            out.append("| US$ per 100 runs | " + " | ".join(
                f"{100 * sum(r['usd'] for r in by[a]) / len(by[a]):.2f}" if by[a] else "–" for a in ARMS) + " |")
        out += ["", "Right results per scenario:", "", "| Scenario | " + " | ".join(ARMS) + " |", "| --- |" + " --- |" * len(ARMS)]
        for s in SCENARIOS:
            cells = [[r for r in by[a] if r["scenario"] == s.name] for a in ARMS]
            if any(cells):
                out.append(f"| {s.name}{'' if s.changed else ' (control)'} | " + " | ".join(
                    f"{sum(r['correct'] for r in c)}/{len(c)}" if c else "–" for c in cells) + " |")
        out.append("")
    out += ["Ranges are 95% intervals (Wilson). They treat runs as independent; repeated runs of one scenario are not fully so,",
            "which makes the ranges look narrower than they are. The scenarios are small and were written for this benchmark,",
            "so read differences between columns, not absolute levels.", ""]
    return "\n".join(out)


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.exists() else []


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--agent", choices=("llm", "scripted"), default="llm")
    ap.add_argument("--model", help="default: KEYSTONE_MODEL, see demo/llm_agent.py")
    ap.add_argument("--repeat", type=int, default=1, help="runs per scenario and set-up")
    ap.add_argument("--jobs", type=int, default=2, help="runs at the same time")
    ap.add_argument("--scenario", action="append", choices=sorted(BY_NAME))
    ap.add_argument("--arm", action="append", choices=ARMS)
    ap.add_argument("--max-tokens-total", type=int, default=5_000_000, help="start no new runs after this many tokens")
    ap.add_argument("--price", type=float, nargs=2, metavar=("IN", "OUT"), help="US$ per million tokens, for the cost row")
    ap.add_argument("--out", type=Path, help="results file (default: bench/gate/results-<model>.jsonl)")
    ap.add_argument("--report-only", action="store_true")
    a = ap.parse_args(argv)

    if a.agent == "scripted":
        clients = {f"scripted-{k}": Scripted(k) for k in ("trusting", "careful", "stamping")}
    elif a.report_only and a.out:
        clients = {}
    else:
        from llm_agent import make_client, model_name
        model = a.model or model_name()
        clients = {model: None if a.report_only else make_client()}
    label = "scripted" if a.agent == "scripted" else "".join(c if c.isalnum() or c in ".-" else "_" for c in next(iter(clients), "x"))
    out = a.out or HERE / f"results-{label}.jsonl"
    if a.agent == "scripted" and not a.report_only:
        out.unlink(missing_ok=True)
    rows = [r for r in load(out)]
    if not a.report_only:
        have: dict[tuple, int] = {}
        for r in rows:
            if not r.get("error"):
                have[r["model"], r["scenario"], r["arm"]] = have.get((r["model"], r["scenario"], r["arm"]), 0) + 1
        # Round by round, so a run that is stopped early still covers all scenarios and set-ups evenly.
        todo = [(m, s, arm) for i in range(a.repeat) for m in clients for s in SCENARIOS for arm in ARMS
                if (not a.scenario or s.name in a.scenario) and (not a.arm or arm in a.arm) and have.get((m, s.name, arm), 0) <= i]
        lock, spent = threading.Lock(), [0]
        out.parent.mkdir(parents=True, exist_ok=True)

        def work(job):
            m, s, arm = job
            if spent[0] >= a.max_tokens_total:
                return
            _current.name = s.name
            try:
                r = run_one(clients[m], m, s, arm)
            except Exception as e:  # noqa: BLE001 - one failed request must not lose the other runs
                r = {"scenario": s.name, "arm": arm, "model": m, "changed": s.changed, "error": f"{type(e).__name__}: {e}"[:500]}
            with lock:
                spent[0] += r.get("input_tokens", 0) + r.get("output_tokens", 0)
                rows.append(r)
                with out.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(r, default=str) + "\n")
                state = r.get("error") or ("right" if r["correct"] else "outdated" if r["outdated"] else "wrong")
                print(f"{m}  {s.name:<18} {arm:<7} {state}", file=sys.stderr)

        with ThreadPoolExecutor(max(1, a.jobs)) as pool:
            list(pool.map(work, todo))
        if spent[0] >= a.max_tokens_total:
            print("Stopped at --max-tokens-total; run the same command again to continue.", file=sys.stderr)
    text = report(rows, tuple(a.price) if a.price else None)
    out.with_suffix(".md").write_text(text, encoding="utf-8")
    print(text)
    return 1 if rows and all(r.get("error") for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
