"""A mock model for demos without Claude.

Same policy as the rule-based model (it reads the files and judges from them),
plus what makes a run watchable: a short first-person narration before every
tool call, a simulated thinking delay (so parallel agents visibly interleave),
and realistic deliverables taken from the scenario's ``deliverables`` block.
It is labelled as a mock everywhere it appears.
"""
from __future__ import annotations

import asyncio
import random
import re

from .rule import RuleLLM


class MockLLM(RuleLLM):
    name = "mock model (offline, no Claude)"

    def __init__(self, scenario: dict, pace: float = 1.0, seed: int = 7):
        super().__init__(scenario)
        self.pace = pace
        self.rng = random.Random(seed)
        tasks = scenario["tasks"]
        retitled = (scenario.get("replan") or {}).get("retitle") or {}
        self.by_text = {t["text"]: k for k, t in tasks.items()} | {text: k for k, text in retitled.items()}
        self.deliverables = scenario.get("deliverables") or {}
        self.redo = scenario.get("redo_deliverables") or {}

    async def create(self, *, agent: str, system: str, tools: list[dict], messages: list[dict],
                     role: str = "") -> dict:
        if self.pace:
            await asyncio.sleep(self.rng.uniform(0.4, 1.3) * self.pace)
        resp = await super().create(agent=agent, system=system, tools=tools, messages=messages, role=role)
        prompt = messages[0]["content"]
        head = dict(re.findall(r"^([A-Z]+): (.*)$", prompt, re.M))
        uses = [b for b in resp["content"] if b["type"] == "tool_use"]
        if uses:
            line = self._narrate(head, uses, messages)
            if line:
                resp["content"] = [{"type": "text", "text": line}, *resp["content"]]
        return resp

    # the rule model writes "Done: <title>"; hand in a real-looking deliverable instead
    def _task(self, agent, head, messages, rounds, action):
        resp = super()._task(agent, head, messages, rounds, action)
        for b in resp["content"]:
            if b.get("type") == "tool_use" and b["name"] == "complete":
                key = self.by_text.get(head["TEXT"])
                table = self.redo if action == "redo_task" else self.deliverables
                if key in table:
                    b["input"]["outputs"] = [table[key]]
        return resp

    def _narrate(self, head: dict, uses: list[dict], messages: list[dict]) -> str:
        first = uses[0]
        name, args = first["name"], first.get("input") or {}
        action, text = head.get("ACTION"), head.get("TEXT", "")
        if action == "verify":
            if name == "read_file":
                files = ", ".join(u["input"]["path"] for u in uses)
                return f"Re-checking \"{text}\". Reading {files}."
            if name == "verify" and args.get("still_true"):
                return "The source still says what I recorded. Confirming it."
            if name == "remember":
                changed = self._changed_line(messages)
                return (f"{args['files'][0]} changed: \"{changed}\". " if changed else "") + \
                    "That no longer supports what I recorded. Recording the new fact."
            if name == "verify":
                targets = [u["input"]["assumption"] for u in uses if u["name"] == "contradict"]
                return ("Marking the old fact as wrong" + (f", contradicting {', '.join(targets)}" if targets else "")
                        + " and leaving a note for the Analyst.")
        if action in ("do_task", "redo_task") and name == "complete":
            out = args.get("outputs", [""])[0]
            what = "Redoing it for the new decision" if action == "redo_task" else "Working on it"
            return f"{what}: {out}"
        if action == "replan":
            if name == "decide":
                return (f"The old recommendation rests on a contradicted assumption. "
                        f"Re-planning: \"{args.get('text')}\".")
            if name == "retitle":
                return "Re-scoping the reopened tasks for the new decision."
        return ""

    @staticmethod
    def _changed_line(messages: list[dict]) -> str:
        """The sentence of the file the agent just read that says what changed."""
        for m in messages[1:]:
            if m["role"] == "user" and isinstance(m["content"], list):
                for b in m["content"]:
                    text = " ".join(line.strip() for line in str(b.get("content", "")).splitlines()
                                    if line.strip() and not line.startswith("#"))
                    for sentence in re.split(r"(?<=[.!?])\s+", text):
                        if re.search(r"(Starting|Since|no longer|removed|not an OSI|now)", sentence, re.I):
                            return sentence.strip().rstrip(".")
        return ""
