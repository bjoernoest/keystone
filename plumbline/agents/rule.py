"""An offline, rule-based stand-in for Claude.

It speaks the same wire format (tool_use blocks in, tool_result blocks out) and
goes through the same harness, MCP tools, sequencer and recording layer as the
live model, so the whole agent pipeline can be tested without an API key. It
works from the context ``next_step`` hands out (no opening ``why`` call) and
judges by reading the files: a belief is refuted only if a source it reads now
has the scenario's changed content.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .. import sources as src


class RuleLLM:
    name = "rule-based"

    def __init__(self, scenario: dict):
        self.sc = scenario
        changed = (Path(scenario["_change_dir"]) / scenario["change"]["copy"]["from"]).read_text()
        self.changed_digest = src.digest(changed)
        texts = {k: v["text"] for k, v in {**scenario["facts"], **scenario["assumptions"]}.items()}
        self.refuted_by_text = {}
        for key, verdict in (scenario.get("recheck") or {}).items():
            if not verdict.get("holds", True):
                self.refuted_by_text[texts[key]] = {
                    **verdict, "contradicts_text": {texts[a] for a in verdict.get("contradicts", [])}}
        self.n = 0

    # ---------------------------------------------------------------- helpers
    def _msg(self, agent: str, blocks: list[dict], stop: str) -> dict:
        self.n += 1
        return {"id": f"msg_rule_{agent}_{self.n}", "type": "message", "role": "assistant", "model": self.name,
                "content": blocks, "stop_reason": stop, "usage": {"input_tokens": 0, "output_tokens": 0}}

    def _tools(self, agent: str, rounds: int, calls: list[tuple[str, dict]]) -> dict:
        blocks = [{"type": "tool_use", "id": f"toolu_{agent}_{rounds}_{i}", "name": name, "input": args}
                  for i, (name, args) in enumerate(calls)]
        return self._msg(agent, blocks, "tool_use")

    def _done(self, agent: str, text: str) -> dict:
        return self._msg(agent, [{"type": "text", "text": text}], "end_turn")

    @staticmethod
    def _turns(messages: list[dict]) -> list[list[str]]:
        """Tool-result contents of each tool-result user turn, oldest first."""
        return [[b["content"] for b in m["content"]] for m in messages[1:]
                if m["role"] == "user" and isinstance(m["content"], list)]

    @staticmethod
    def _context(prompt: str) -> dict:
        m = re.search(r"```json\n(.*?)\n```", prompt, re.S)
        return json.loads(m.group(1)) if m else {}

    # ------------------------------------------------------------------ policy
    async def create(self, *, agent: str, system: str, tools: list[dict], messages: list[dict],
                     role: str = "") -> dict:
        prompt = messages[0]["content"]
        head = dict(re.findall(r"^([A-Z]+): (.*)$", prompt, re.M))
        rounds = sum(1 for m in messages if m["role"] == "assistant")
        action = head["ACTION"]
        if action == "verify":
            return self._verify(agent, head, self._context(prompt), messages, rounds)
        if action in ("do_task", "redo_task"):
            return self._task(agent, head, messages, rounds, action)
        if action == "replan":
            return self._replan(agent, prompt, rounds)
        return self._done(agent, "Unknown action.")

    def _verify(self, agent, head, ctx, messages, rounds):
        nid = head["ID"]
        files = ctx.get("sources", [])
        if rounds == 0:
            if not files:
                return self._tools(agent, rounds, [("verify", {"id": nid, "still_true": True,
                                                               "note": "no file source to contradict it"})])
            return self._tools(agent, rounds, [("read_file", {"path": f}) for f in files])
        turns = self._turns(messages)
        verdict = self.refuted_by_text.get(head["TEXT"])
        refuted = bool(files) and verdict is not None and any(
            src.digest(t) == self.changed_digest for t in turns[0])
        if rounds == 1 and files:
            if not refuted:
                return self._tools(agent, rounds, [("verify", {"id": nid, "still_true": True,
                                                               "note": "sources unchanged in substance"})])
            nf = verdict["new_fact"]
            return self._tools(agent, rounds, [("remember", {"text": nf["text"], "files": [nf["source"]]})])
        if rounds == 2 and refuted:
            new_id = json.loads(turns[1][0])["id"]
            nf = verdict["new_fact"]
            note = f'{nf["text"]} (re-read {nf["source"]})'
            if head["KIND"] == "Assumption":
                targets = [nid]
                calls = [("contradict", {"fact": new_id, "assumption": nid})]
            else:
                targets = [a["id"] for a in ctx.get("assumptions_resting_on_it", [])
                           if a["text"] in verdict["contradicts_text"]]
                calls = [("verify", {"id": nid, "still_true": False, "note": f"disproved by {new_id}"})]
                calls += [("contradict", {"fact": new_id, "assumption": a}) for a in targets]
            calls += [("note", {"about": a, "text": note}) for a in targets]
            return self._tools(agent, rounds, calls)
        return self._done(agent, f"{nid}: {'contradicted' if refuted else 're-confirmed'}.")

    def _task(self, agent, head, messages, rounds, action):
        tid = head["ID"]
        if rounds == 0:
            verb = "Redone" if action == "redo_task" else "Done"
            return self._tools(agent, rounds, [("complete", {"task": tid, "outputs": [f"{verb}: {head['TEXT']}"]})])
        turns = self._turns(messages)
        last = json.loads(turns[-1][0]) if turns else {}
        if isinstance(last, dict) and last.get("status") == "discarded":
            return self._done(agent, "stopped")
        return self._done(agent, f"{tid} complete.")

    def _replan(self, agent, prompt, rounds):
        """Retitle the reopened tasks first, then replace the decision (which releases them)."""
        plan = self.sc.get("replan") or {}
        lines = dict((m[1], m[0]) for m in re.findall(r'^- ([a-z]+-\d+): "(.*)"$', prompt, re.M))  # text -> id
        retitles = [("retitle", {"id": lines[self.sc["tasks"][k]["text"]], "text": text})
                    for k, text in (plan.get("retitle") or {}).items() if self.sc["tasks"][k]["text"] in lines]
        decides = []
        for key, d in plan.items():
            if key == "retitle":
                continue
            rest_text = {**{k: v["text"] for k, v in self.sc["decisions"].items()},
                         **{k: v["text"] for k, v in self.sc["assumptions"].items()}}
            rests = [lines[rest_text[k]] for k in d["rests_on"]]
            sup = lines.get(self.sc["decisions"][d["supersedes"]]["text"]) if d.get("supersedes") else None
            decides.append(("decide", {"text": d["text"], "rests_on": rests, "supersedes": sup}))
        batches = [b for b in (retitles, decides) if b]
        if rounds < len(batches):
            return self._tools(agent, rounds, batches[rounds])
        return self._done(agent, "Re-planned.")
