"""Does a cited paper say what the draft cites it for? The model compares; its verdict needs a sentence from the cited paper."""
from __future__ import annotations

import math
from collections import Counter

from .extract import _RULES, Say, _list, _show
from .llm import Model, ModelError, ask_json
from .lookup import words
from .read import Draft, Passage
from .text import clean, numbers, sentence_span

COMPARE = f"""You check citations. You get sentences from a draft and the text of one paper they cite. {_RULES}

For each sentence, decide whether the cited paper says what it is cited for. A sentence may cite several papers and make several
points: judge only the part this paper can be cited for.
- "supported": the paper says it.
- "different": the paper is about the same point but says something else: another species, group or condition, a weaker or
  stronger effect, other numbers, only a correlation, or the paper repeats it from another source.
- "contradicted": the paper says the opposite.
- "not_found": the text does not speak about it. Use this whenever you are not sure.
"quote" is the one sentence from the paper that decides it; leave it empty for "not_found".
"difference" says in one short sentence what differs; leave it empty for "supported" and "not_found".

{{"checks": [{{"id": "C1", "verdict": "supported", "quote": "...", "difference": ""}}]}}"""

VERDICTS = ("supported", "different", "contradicted")


def _passages(text: Draft, claims: list[str], size: int) -> tuple[list[Passage], bool]:
    """The whole text when it fits, otherwise the passages that share the rarest words with the claims."""
    if sum(len(p.text) + 20 for p in text.passages) <= size:
        return text.passages, True
    bags = {p.id: set(words(p.text)) for p in text.passages}
    seen = Counter(w for bag in bags.values() for w in bag)
    wanted = [{w for w in words(c) if len(w) > 2} for c in claims]
    weight = {w: math.log(1 + len(bags) / seen[w]) for w in seen}

    def value(p: Passage) -> float:  # the best fit to any one claim, so that no claim is left out
        return max(sum(weight[w] for w in c & bags[p.id]) for c in wanted)

    chosen, used = [], 0
    for p in sorted(text.passages, key=lambda p: (p.role != "abstract", -value(p))):
        if used + len(p.text) + 20 <= size:
            chosen.append(p)
            used += len(p.text) + 20
    order = {p.id: i for i, p in enumerate(text.passages)}
    return sorted(chosen, key=lambda p: order[p.id]), False


def citing(paper: dict, item: dict) -> list[tuple[dict, dict]]:
    return [(c, x) for c in paper["claims"] for x in c["supported_by"] if x["to"] == item["id"]]


def compare(paper: dict, draft: Draft, item: dict, text: Draft, kind: str, model: Model, size: int, say: Say = lambda s: None) -> None:
    """``kind`` is "full text" or "abstract". Writes a ``check`` on every link from a claim to this paper."""
    pairs = citing(paper, item)
    by_id = {p.id: p for p in draft.passages}
    sentence: dict[str, str] = {}
    marks: dict[str, str] = {}
    alone: dict[str, bool] = {}
    for c, _ in pairs:
        p = by_id[c["passage"]]
        at = p.text.find(c["quote"])
        a, b = sentence_span(p.text, at, at + len(c["quote"]))
        cites = [m for m in draft.cites(p) if m.start < b and m.end > a]
        sentence[c["id"]] = p.text[a:b]
        marks[c["id"]] = ", ".join(m.raw for m in cites if item["id"][6:] in m.refs)
        alone[c["id"]] = len({r for m in cites for r in m.refs}) == 1
    everything = [n for p in text.passages for n in numbers(p.text)] if kind == "full text" else []
    for i in range(0, len(pairs), 6):
        batch = pairs[i:i + 6]
        passages, whole = _passages(text, [sentence[c["id"]] for c, _ in batch], size)
        asked = "\n".join(f"{c['id']} {sentence[c['id']]} (this paper is {marks[c['id']] or 'cited here'})" for c, _ in batch)
        prompt = f"Sentences of the draft:\n{asked}\n\nThe cited paper: {item['text'][:300]}\n\n{_show(passages)}"
        try:
            answers = {a.get("id"): a for a in _list(ask_json(model, COMPARE, prompt, say), "checks") if isinstance(a.get("id"), str)}
        except ModelError as e:
            say(f"  not compared: {e}")
            for _, x in batch:
                x["check"] = {"verdict": "unchecked", "why": f"the model gave no usable answer ({e})"}
            continue
        for c, x in batch:
            x["check"] = check = _verdict(answers.get(c["id"], {}), text, passages, kind, whole)
            missing = [n.raw for n in numbers(c["quote"], draft.cites(by_id[c["passage"]]))
                       if (n.percent or n.decimals) and not any(n.agrees(m) for m in everything)]
            if everything and missing and alone[c["id"]]:
                check["numbers"] = list(dict.fromkeys(missing))


def _verdict(a: dict, text: Draft, passages: list[Passage], kind: str, whole: bool) -> dict:
    verdict, quote = a.get("verdict"), clean(str(a.get("quote") or ""))
    if verdict in VERDICTS:
        at = text.locate(quote) if len(quote.split()) >= 4 else None
        if at and at[0].id in {p.id for p in passages}:
            p, start, end = at
            out = {"verdict": verdict, "quote": p.text[start:end], "where": p.section or p.role, "read": kind}
            difference = clean(str(a.get("difference") or ""))[:300]
            return {**out, "difference": difference} if difference and verdict != "supported" else out
        return {"verdict": "unchecked", "why": "the model gave a verdict without a sentence that stands in the paper", "read": kind}
    why = {"abstract": "the abstract does not mention it, and the full text is not freely available",
           "full text": "no sentence about it was found" + ("" if whole else " in the parts that were read")}[kind]
    return {"verdict": "unchecked", "why": why, "read": kind}
