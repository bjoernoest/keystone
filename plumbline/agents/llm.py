"""Model access for the demo agents: live Claude calls, recording, and replay.

Every model call goes through ``LLM.create(agent, system, tools, messages)``
and returns the response as a plain dict (the Messages API wire shape). That
keeps recording and replay byte-exact: the harness appends the same dicts to
the conversation whether they came from the API or from a recording.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Protocol

DEFAULT_MODEL = os.environ.get("PLUMBLINE_MODEL", "claude-opus-5-5")
DEFAULT_EFFORT = os.environ.get("PLUMBLINE_EFFORT", "medium")


def model_for(role: str) -> str:
    """Per-role override, e.g. PLUMBLINE_MODEL_WORKER=claude-sonnet-5-5; otherwise PLUMBLINE_MODEL."""
    return os.environ.get(f"PLUMBLINE_MODEL_{role.upper()}", DEFAULT_MODEL)


class LLM(Protocol):
    name: str

    async def create(self, *, agent: str, system: str, tools: list[dict],
                     messages: list[dict], role: str = "") -> dict: ...


def request_digest(model: str, system: str, tools: list[dict], messages: list[dict]) -> str:
    blob = json.dumps({"model": model, "system": system, "tools": tools, "messages": messages},
                      sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


class AnthropicLLM:
    """Live Claude calls (Messages API, manual tool loop driven by the harness)."""

    def __init__(self, model: str | None = None, effort: str = DEFAULT_EFFORT, max_tokens: int = 16000):
        import anthropic

        self.client = anthropic.AsyncAnthropic()
        self.model = model  # None: per role via model_for()
        self.effort = effort
        self.max_tokens = max_tokens
        self.name = model or DEFAULT_MODEL

    async def create(self, *, agent: str, system: str, tools: list[dict], messages: list[dict],
                     role: str = "") -> dict:
        # Claude Opus 5.5: thinking is always on (no `thinking` param); effort is set explicitly
        # because its default is medium. Server-side fallbacks retry a refused request on
        # another model inside the same call. Top-level cache_control caches the stable prefix
        # (tools + system, identical for every call of a role) and the growing conversation.
        response = await self.client.beta.messages.create(
            model=self.model or model_for(role),
            cache_control={"type": "ephemeral"},
            max_tokens=self.max_tokens,
            system=system,
            tools=tools,
            messages=messages,
            output_config={"effort": self.effort},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        return response.to_dict()


class RecordingLLM:
    """Wraps another LLM and appends every exchange to a JSONL file."""

    def __init__(self, inner: LLM, path: Path):
        self.inner = inner
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("")
        self.seq: dict[str, int] = {}
        self.name = f"record({inner.name})"

    async def create(self, *, agent: str, system: str, tools: list[dict], messages: list[dict],
                     role: str = "") -> dict:
        response = await self.inner.create(agent=agent, system=system, tools=tools, messages=messages, role=role)
        n = self.seq.get(agent, 0)
        self.seq[agent] = n + 1
        entry = {"agent": agent, "seq": n, "model": self.inner.name,
                 "request_sha256": request_digest(self.inner.name, system, tools, messages),
                 "response": response}
        with self.path.open("a") as f:
            f.write(json.dumps(entry, sort_keys=True) + "\n")
        return response


class ReplayMismatch(RuntimeError):
    pass


class ReplayLLM:
    """Plays back a recording. Fails loudly if the harness asks something it never asked."""

    def __init__(self, path: Path, strict: bool = True):
        self.entries: dict[tuple[str, int], dict] = {}
        for line in Path(path).read_text().splitlines():
            if line.strip():
                e = json.loads(line)
                self.entries[(e["agent"], e["seq"])] = e
        self.seq: dict[str, int] = {}
        self.strict = strict
        self.used = 0
        self.name = next(iter(self.entries.values()))["model"] if self.entries else "replay"

    async def create(self, *, agent: str, system: str, tools: list[dict], messages: list[dict],
                     role: str = "") -> dict:
        n = self.seq.get(agent, 0)
        self.seq[agent] = n + 1
        entry = self.entries.get((agent, n))
        if entry is None:
            raise ReplayMismatch(f"recording has no call #{n} for {agent}")
        if self.strict and entry["request_sha256"] != request_digest(entry["model"], system, tools, messages):
            raise ReplayMismatch(
                f"request #{n} of {agent} differs from the recording: the graph or prompts changed since it "
                "was recorded. Re-record with `plumbline demo --agents llm --record`.")
        self.used += 1
        return entry["response"]

    @property
    def unused(self) -> int:
        return len(self.entries) - self.used


def text_of(response: dict) -> str:
    return "\n".join(b.get("text", "") for b in response.get("content", []) if b.get("type") == "text")


def tool_uses(response: dict) -> list[dict]:
    return [b for b in response.get("content", []) if b.get("type") == "tool_use"]


def usage_tokens(response: dict) -> tuple[int, int]:
    u: dict[str, Any] = response.get("usage") or {}
    return int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0)
