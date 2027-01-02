"""The model is the user's choice: a local server, any OpenAI-compatible endpoint, the Anthropic API, or Claude Code.

A model gets text and returns JSON. It has no tools, and nothing it returns is used without a check.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.request
from typing import Callable, Protocol
from urllib.parse import urlsplit


class ModelError(RuntimeError):
    """The model could not be reached or did not give a usable answer."""


class Model(Protocol):
    name: str
    goes_to: str  # where the text is sent, in plain words

    def ask(self, system: str, prompt: str) -> str: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # a redirect could carry the draft and the key to another server
        return None


def _post(url: str, body: dict, headers: dict, timeout: float) -> dict:
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json", **headers})
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise ModelError(f"{urlsplit(url).netloc} answered {e.code}: {e.read(500).decode('utf-8', 'replace')}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ModelError(f"no answer from {urlsplit(url).netloc}: {getattr(e, 'reason', e)}") from e
    except ValueError as e:
        raise ModelError(f"{urlsplit(url).netloc} did not answer with JSON") from e


class OpenAICompatible:
    """Ollama, vLLM, LM Studio, LiteLLM, OpenAI and others that offer /chat/completions."""

    def __init__(self, model: str, base_url: str, key: str | None = None, timeout: float = 900):
        parts = urlsplit(base_url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ModelError(f"not a web address: {base_url}")
        self.name, self.url, self.key, self.timeout = model, base_url.rstrip("/"), key, timeout
        local = parts.hostname in ("localhost", "127.0.0.1", "::1")
        self.goes_to = f"{parts.netloc} ({'this computer' if local else 'another computer'})"

    def ask(self, system: str, prompt: str) -> str:
        body = {"model": self.name, "messages": [{"role": "system", "content": system},
                                                 {"role": "user", "content": prompt}]}
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        answer = _post(f"{self.url}/chat/completions", body, headers, self.timeout)
        try:
            choice = answer["choices"][0]
            text = choice["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as e:
            raise ModelError(f"unexpected answer from {self.goes_to}") from e
        seen = (answer.get("usage") or {}).get("prompt_tokens")
        if isinstance(seen, int) and 0 < seen < len(system + prompt) / 9:
            raise ModelError(f"the server read only {seen} tokens of about {len(system + prompt) // 4}: its context "
                             "window is too small. Raise it (Ollama: OLLAMA_CONTEXT_LENGTH) or lower --chunk")
        if choice.get("finish_reason") == "length":
            raise ModelError("the answer was cut off: raise the server's output limit or lower --chunk")
        return text


class Anthropic:
    def __init__(self, model: str, key: str, timeout: float = 900):
        self.name, self.key, self.timeout = model, key, timeout
        self.goes_to = "the Anthropic API (api.anthropic.com)"

    def ask(self, system: str, prompt: str) -> str:
        answer = _post("https://api.anthropic.com/v1/messages",
                       {"model": self.name, "max_tokens": 16000, "system": system,
                        "messages": [{"role": "user", "content": prompt}]},
                       {"x-api-key": self.key, "anthropic-version": "2023-06-01"}, self.timeout)
        if answer.get("stop_reason") == "max_tokens":
            raise ModelError("the answer was cut off: lower --chunk")
        return "".join(b.get("text", "") for b in answer.get("content", []) if b.get("type") == "text")


class ClaudeCode:
    """The user's own Claude, through the ``claude`` command they are signed in to. All tools are switched off."""

    def __init__(self, model: str | None = None, command: str = "claude", timeout: float = 900):
        self.model, self.command, self.timeout = model, command, timeout
        self.name = f"claude-code ({model or 'default model'})"
        self.goes_to = "Claude, through your own Claude Code sign-in"

    def ask(self, system: str, prompt: str) -> str:
        cmd = [self.command, "-p", "--output-format", "json", "--tools", "", "--safe-mode", "--strict-mcp-config",
               "--no-session-persistence", "--system-prompt", system]
        if self.model:
            cmd += ["--model", self.model]
        with tempfile.TemporaryDirectory() as empty:  # so no project file is picked up
            try:
                run = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",
                                     cwd=empty, timeout=self.timeout)
            except FileNotFoundError as e:
                raise ModelError("the command 'claude' was not found: install Claude Code, or choose another --llm") from e
            except subprocess.TimeoutExpired as e:
                raise ModelError(f"Claude Code gave no answer within {self.timeout:.0f} s") from e
        try:
            answer = json.loads(run.stdout)
            if isinstance(answer, list):
                answer = next(x for x in reversed(answer) if x.get("type") == "result")
            text = answer["result"]
        except (ValueError, KeyError, TypeError, StopIteration) as e:
            raise ModelError(f"Claude Code failed: {(run.stderr or run.stdout).strip()[:400]}") from e
        if run.returncode or answer.get("is_error"):
            raise ModelError(f"Claude Code failed: {text[:400]}")
        return text


CHUNK = {"ollama": 8_000, "openai": 24_000, "anthropic": 40_000, "claude": 40_000}


def choose(kind: str, model: str | None = None, base_url: str | None = None, env: dict | None = None) -> Model:
    """Keys come from the environment only, so they never end up in a shell history or a report."""
    env = os.environ if env is None else env
    if kind == "claude":
        return ClaudeCode(model)
    if not model:
        raise ModelError(f"--llm {kind} needs --model")
    if kind == "ollama":
        return OpenAICompatible(model, base_url or "http://localhost:11434/v1", env.get("KEYSTONE_PAPER_KEY"))
    if kind == "openai":
        url = base_url or "https://api.openai.com/v1"
        key = env.get("KEYSTONE_PAPER_KEY")
        if urlsplit(url).hostname == "api.openai.com":  # this key is never sent to another server
            key = key or env.get("OPENAI_API_KEY")
        return OpenAICompatible(model, url, key)
    if kind == "anthropic":
        if not env.get("ANTHROPIC_API_KEY"):
            raise ModelError("--llm anthropic needs the key in ANTHROPIC_API_KEY")
        return Anthropic(model, env["ANTHROPIC_API_KEY"])
    raise ModelError(f"unknown --llm {kind}")


def parse(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    decoder = json.JSONDecoder()
    for m in re.finditer(r"\{", text):
        try:
            value, _ = decoder.raw_decode(text, m.start())
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    raise ModelError("the model did not answer with JSON")


def ask_json(model: Model, system: str, prompt: str, say: Callable[[str], None] = lambda s: None) -> dict:
    try:
        return parse(model.ask(system, prompt))
    except ModelError as e:
        if "did not answer with JSON" not in str(e):
            raise
        say("  answer was not JSON, asking once more")
    return parse(model.ask(system, prompt + "\n\nAnswer with the JSON object only."))
