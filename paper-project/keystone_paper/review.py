"""Draft a review from a joined graph. Counts, tables and references are computed; a model may only word what the claims say."""
from __future__ import annotations

import re
from collections import Counter

from .checks import score
from .combine import _keys, resolve
from .extract import _RULES, Say, _ids, _list
from .llm import Model, ModelError, ask_json
from .paper import GraphError, failed
from .report import support
from .text import clean, numbers, short

FORMAT = 1
PER_SECTION = 25

THEMES = f"""You plan a review article from a list of claims taken from papers. {_RULES}

Put every claim under one theme. Use 2 to 8 themes for the whole review, each a short plain heading about the subject, not about the
papers. When themes are given already, use them and add a new one only when none fits.

{{"themes": [{{"name": "...", "claims": ["p1.C1", "p2.C4"]}}]}}"""

WRITE = f"""You write one section of a review article. {_RULES}

You get claims, each with the results behind it. Write the section as a list of sentences in reading order.
- Every sentence says only what its claims or results say, in your own words. Name them in "claims".
- Keep the species, conditions and limits of the claims. Do not make an effect stronger, wider or more certain. A correlation stays a correlation.
- Use only numbers that stand in the claims or results.
- Claims marked as opposite must be presented as a disagreement.
- Do not count papers or datasets, and do not name papers or authors: that is added later.
- No introduction, no closing sentence, no advice, nothing from your own knowledge.

{{"sentences": [{{"text": "...", "claims": ["p1.C1", "p2.C4"]}}]}}"""

CHECK = f"""You check sentences of a review article against the claims they are based on. {_RULES}

"holds" is true only when everything in the sentence is said by its claims or results. It is false when the sentence is wider, stronger
or more certain, leaves out a condition that matters, turns a correlation into a cause, or adds anything.

{{"checks": [{{"id": "s1", "holds": true, "why": ""}}]}}"""


def bare(quote: str) -> str:
    """A quote without the citation marks of its own paper. They would be mixed up with those of the review."""
    return clean(re.sub(r"\s?(?:\[[\d\s,;\u2013-]+\]|\[[^\]]*@[^\]]*\])", "", quote))


class Evidence:
    """The joined graph, seen claim by claim."""

    def __init__(self, paper: dict):
        if not paper.get("sources"):
            raise GraphError("a review needs a joined graph: run 'combine' or 'collect' first")
        self.paper, self.result = paper, score(paper)
        self.rows = {r["id"]: r for r in self.result["claims"]}
        full = resolve(paper)
        self.claims = {c["id"]: c for c in full["claims"]}
        self.results = {r["id"]: r for r in full["results"]}
        self.papers = {p["id"]: p for p in full["papers"]}
        self.names = {d["id"]: d["name"] for d in full["datasets"]}
        self.sources = {s["key"]: s for s in paper["sources"]}
        self.own = {s["paper"]: s["key"] for s in paper["sources"] if s.get("paper")}
        top = {m: r["id"] for r in self.rows.values() for m in r["members"]}
        self.opposite = [(top[s["a"]], top[s["b"]]) for s in paper["suggestions"] if s["decision"] == "opposite"]
        self.keys = _keys(paper)
        for r in self.rows.values():
            r["said"] = bare(r["quote"])

    def usable(self) -> list[str]:
        """Claims with evidence, or that another paper disputes. The best supported come first."""
        disputed = {x for pair in self.opposite for x in pair}
        rows = [r for r in self.rows.values() if r["evidence"] or r["id"] in disputed]
        return [r["id"] for r in sorted(rows, key=lambda r: (-r["low"], -r["high"], -len(r["papers"]), r["id"]))]

    def behind(self, cid: str) -> list[dict]:
        return [self.results[x] for x in self.rows[cid]["evidence"] if x in self.results]

    def references(self, cid: str) -> list[tuple[str, str]]:
        """What to cite for a claim: the papers that show it. One that only repeats it from elsewhere gives its own references."""
        out: list[tuple[str, str]] = []
        for m in self.rows[cid]["members"]:
            c = self.claims[m]
            links = [x["to"] for x in c["supported_by"] if not failed(x)]
            cited = [x for x in links if x in self.papers and not self.papers[x].get("retracted")]
            if cited and len(cited) == len(links):
                out += [("source", self.own[x]) if x in self.own else ("cited", x) for x in cited]
            else:
                out.append(("source", c["source"]))
        return list(dict.fromkeys(out))

    def card(self, cid: str) -> str:
        lines = [f"{cid} {self.rows[cid]['said']}"]
        lines += [f"  result: {bare(r['quote'])}" for r in self.behind(cid)[:5]]
        lines += [f"  opposite of: {b if a == cid else a}" for a, b in self.opposite if cid in (a, b)]
        return "\n".join(lines)


# --- writing --------------------------------------------------------------------------------------

def _themes(ev: Evidence, ids: list[str], model: Model, size: int, say: Say) -> dict[str, list[str]]:
    themes: dict[str, list[str]] = {}
    left, step = list(ids), max(20, size // 220)
    while left:
        batch, left = left[:step], left[step:]
        say(f"Sorting {len(batch)} claims into themes")
        given = "Themes so far: " + "; ".join(themes) + "\n\n" if themes else ""
        text = "\n".join(f"{i} {short(ev.rows[i]['said'], 200)}" for i in batch).replace("</text>", "")
        seen: set[str] = set()
        for t in _list(ask_json(model, THEMES, f"{given}<text>\n{text}\n</text>", say), "themes"):
            name = clean(re.sub(r"[#|*<>\n]", " ", str(t.get("name") or "")))[:90]
            mine = [i for i in dict.fromkeys(_ids(t.get("claims"))) if i in batch and i not in seen]
            if name and mine:
                seen |= set(mine)
                themes.setdefault(next((k for k in themes if k.casefold() == name.casefold()), name), []).extend(mine)
        rest = [i for i in batch if i not in seen]
        if rest:
            themes.setdefault("Other findings", []).extend(rest)
    if "Other findings" in themes:
        themes["Other findings"] = themes.pop("Other findings")
    for a, b in ev.opposite:  # the two sides of a disagreement belong in one section
        x, y = (next((k for k, v in themes.items() if i in v), None) for i in (a, b))
        if x and y and x != y:
            themes[y].remove(b)
            themes[x].append(b)
    order = {i: n for n, i in enumerate(ids)}
    return {k: sorted(v, key=order.get) for k, v in themes.items() if v}


def _gate(ev: Evidence, text: str, cites: list[str], allowed: set[str]) -> str:
    """Why a sentence cannot stay, or ""."""
    if not text or not cites:
        return "names no claim"
    if unknown := [c for c in cites if c not in allowed]:
        return f"names claims it was not given: {', '.join(unknown)}"
    if re.search(r"\[[^\]]*\]|\bet al\b", text):
        return "names papers or adds its own citation"
    known = [n for c in cites for x in [ev.claims[m] for m in ev.rows[c]["members"]] + ev.behind(c) for n in numbers(bare(x["quote"]))]
    for n in numbers(text):
        if not any(n.agrees(k) for k in known) and not (n.value == 1 and not n.percent and n.raw.isalpha()):
            return f"the number {n.raw} is not in its claims"
    return ""


def _write(ev: Evidence, name: str, ids: list[str], model: Model, checker: Model, say: Say, dropped: list[dict]) -> list[dict]:
    chosen = ids[:PER_SECTION]
    cards = {i: ev.card(i) for i in chosen}
    say(f"Writing: {name}")
    answer = ask_json(model, WRITE, f"Section: {name}\n\n<text>\n" + "\n".join(cards.values()).replace("</text>", "") + "\n</text>", say)
    kept: list[dict] = []
    for s in _list(answer, "sentences"):
        text, cites = clean(str(s.get("text") or "")), list(dict.fromkeys(_ids(s.get("claims"))))
        if why := _gate(ev, text, cites, set(chosen)):
            dropped.append({"section": name, "text": text[:400], "why": why})
        else:
            kept.append({"text": text, "claims": cites})
    passed: list[dict] = []
    for i in range(0, len(kept), 10):
        batch = {f"s{n}": s for n, s in enumerate(kept[i:i + 10], i + 1)}
        say(f"Checking {len(batch)} sentences")
        ask = "\n\n".join(f"{k} {s['text']}\n" + "\n".join("  " + line for c in s["claims"] for line in cards[c].splitlines()) for k, s in batch.items())
        try:
            said = {str(a.get("id")): a for a in _list(ask_json(checker, CHECK, f"<text>\n{ask.replace('</text>', '')}\n</text>", say), "checks")}
        except ModelError as e:
            said = {k: {"why": f"the check gave no answer ({e})"} for k in batch}
        for k, s in batch.items():
            a = said.get(k, {})
            if a.get("holds") is True:
                passed.append(s)
            else:
                dropped.append({"section": name, "text": s["text"], "why": "did not pass the second check" + (f": {clean(str(a['why']))[:200]}" if a.get("why") else "")})
    return passed


def draft(paper: dict, title: str = "", model: Model | None = None, size: int = 24_000, say: Say = lambda s: None,
          checker: Model | None = None) -> dict:
    """``checker`` does the second check. Without one, the model that writes also checks."""
    ev = Evidence(paper)
    ids, dropped, notes = ev.usable(), [], []
    if not ids:
        raise GraphError("no claim in this graph has evidence, so there is nothing to review")
    sections: list[dict] = []
    if model:
        for name, mine in _themes(ev, ids, model, size, say).items():
            try:
                sentences = _write(ev, name, mine, model, checker or model, say, dropped)
            except ModelError as e:
                sentences = []
                notes.append(f"Section not written: {name} ({e}).")
            sections.append({"name": name, "claims": mine, "sentences": sentences})
    else:
        sections.append({"name": "Claims and their evidence", "claims": ids, "sentences": []})
    snapshot = {ev.keys[m]: [ev.rows[i]["low"], ev.rows[i]["high"], sorted(ev.sources[k]["doi"] or ev.sources[k]["sha256"] or ev.sources[k]["draft"] for k in ev.rows[i]["papers"])]
                for i in ids for m in ev.rows[i]["members"]}
    for s in sections:
        for x in s["sentences"]:
            x["keys"] = [ev.keys[c] for c in x["claims"]]
    return {"format": FORMAT, "title": title or "Review draft", "model": model.name if model else "",
            "checked_by": (checker or model).name if model else "", "sections": sections, "left_out": dropped,
            "notes": notes, "evidence": snapshot, "opposite": [sorted((ev.keys[a], ev.keys[b])) for a, b in ev.opposite]}


# --- the page -------------------------------------------------------------------------------------

def _count(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def markdown(paper: dict, review: dict) -> str:
    ev = Evidence(paper)
    numbered: dict[tuple[str, str], int] = {}

    def cite(ids: list[str]) -> str:
        refs = list(dict.fromkeys(r for i in ids for r in ev.references(i)))
        return "[" + ", ".join(str(n) for n in sorted(numbered.setdefault(r, len(numbered) + 1) for r in refs)) + "]" if refs else ""

    def placed(text: str, mark: str) -> str:
        m = re.search(r"[.!?]$", text)
        return f"{text[:-1]} {mark}{m[0]}" if m else f"{text} {mark}."

    ids = ev.usable()
    out = [f"# {review['title']}", "", "*Draft. " + ("The sentences were written by a model from claims in the papers and passed two checks. " if review["model"] else "")
           + "Read the cited papers before you use it.*", ""]
    strong = [i for i in ids if ev.rows[i]["low"] >= 2][:5]
    single = [i for i in ids if ev.rows[i]["high"] == 1 and len(ev.rows[i]["papers"]) > 1]
    out += ["## In short", "", f"{_count(len(paper['sources']), 'paper')}, {_count(len(ids), 'claim')} with evidence."]
    if strong:
        out += ["", "**Best supported**", ""] + [f"- {placed(ev.rows[i]['said'], cite([i]))} Independent sources: {support(ev.rows[i])}." for i in strong]
    if single:
        out += ["", "**Said by several papers, but from one source**", ""]
        for i in single[:5]:
            data = [ev.names[d] for d in ev.rows[i]["data"]]
            out.append(f"- {placed(ev.rows[i]['said'], cite([i]))} {_count(len(ev.rows[i]['papers']), 'paper')}" + (f", all from {data[0]}." if data else ", one source."))
    if ev.opposite:
        out += ["", "**Where papers disagree**", ""]
        for a, b in ev.opposite:
            shared = [ev.names[d] for d in set(ev.rows[a]["data"]) & set(ev.rows[b]["data"])]
            out.append(f"- \u201c{ev.rows[a]['said']}\u201d {cite([a])} against \u201c{ev.rows[b]['said']}\u201d {cite([b])}. Independent sources: {support(ev.rows[a])} and {support(ev.rows[b])}."
                       + (f" Both use {', '.join(sorted(shared))}." if shared else ""))
    for s in review["sections"]:
        out += ["", f"## {s['name']}", ""]
        if s["sentences"]:
            out += [" ".join(placed(x["text"], cite(x["claims"])) for x in s["sentences"]), ""]
        out += ["| Claim | Independent sources | Papers | |", "|---|---|---|---|"]
        out += [f"| {ev.rows[i]['said'].replace('|', '/')} {cite([i])} | {support(ev.rows[i])} | {len(ev.rows[i]['papers'])} | {i} |" for i in s["claims"] if i in ev.rows]
    alone = Counter(d for i in ids if ev.rows[i]["high"] == 1 for d in ev.rows[i]["data"])
    bare = [r for r in ev.rows.values() if not r["evidence"] and r["main"] and r["id"] not in ids]
    out += ["", "## Gaps", ""]
    out += [f"- {_count(n, 'claim')} rest{'s' if n == 1 else ''} on {ev.names[d]} alone." for d, n in alone.most_common(5)]
    out += [f"- No evidence was found in the papers for: \u201c{r['said']}\u201d ({r['papers'][0]})" for r in bare[:10]]
    if len(bare) > 10:
        out.append(f"- {len(bare) - 10} more claims without evidence are in the graph.")
    if not alone and not bare:
        out.append("None were found in the graph. That does not mean there are none.")
    out += ["", "## References", ""]
    for (kind, x), n in sorted(numbered.items(), key=lambda v: v[1]):
        if kind == "source":
            s = ev.sources[x]
            text = (s.get("reference") or s["title"] or s["draft"]).rstrip(".") + (f". doi:{s['doi']}" if s["doi"] else "") + (". RETRACTED" if s.get("retracted") else "")
        else:
            p = ev.papers[x]
            text = f"{p['text']}. *Not read here: cited in {', '.join(p['sources'])}.*"
        out.append(f"{n}. {text}")
    open_ = ev.result["undecided"]
    out += ["", "## How this draft was made", "",
            f"- It covers only the {_count(len(paper['sources']), 'paper')} in the graph: " + "; ".join(f"{k} {short(s['title'] or s['draft'], 80)}" for k, s in ev.sources.items()) + ".",
            "- It is not a systematic review. Study quality, effect sizes and the search for papers were not assessed.",
            f"- {_count(ev.result['unchecked_links'], 'link')} between claims and evidence {'is' if ev.result['unchecked_links'] == 1 else 'are'} a model's proposal that nobody has confirmed.",
            "- Independent sources are separate datasets. A range means the data behind some evidence is unknown or may be the same."]
    if review["model"]:
        other = review.get("checked_by", review["model"])
        out.append(f"- Written by {review['model']}, checked by " + ("the same model, which can miss its own mistakes." if other == review["model"] else f"{other}."))
    if open_:
        out.append(f"- {'1 possible match is' if open_ == 1 else f'{open_} possible matches are'} undecided, so the same claim may appear twice.")
    out += [f"- {n}" for n in review["notes"]]
    if review["left_out"]:
        out += ["", f"### Left out ({len(review['left_out'])})", "", "These sentences failed a check.", ""]
        out += [f"- {x['section']}: \u201c{x['text']}\u201d: {x['why']}" for x in review["left_out"]]
    return "\n".join(out) + "\n"


def validate(review: object) -> dict:
    if not isinstance(review, dict) or review.get("format") != FORMAT or not isinstance(review.get("evidence"), dict):
        raise GraphError("not a review of this version")
    return review


def changes(paper: dict, old: dict) -> list[dict]:
    """What to look at again in a review after the graph has changed. No model is used."""
    ev = Evidence(paper)
    now = {ev.keys[m]: (ev.rows[i], i) for i in ev.rows for m in ev.rows[i]["members"]}
    opposite = {tuple(sorted((ev.keys[a], ev.keys[b]))) for a, b in ev.opposite} - {tuple(x) for x in old["opposite"]}
    against = {k: pair for pair in opposite for k in pair}

    def reason(key: str) -> str:
        if key not in now:
            return "the claim is no longer in the graph"
        row, before = now[key][0], old["evidence"].get(key)
        if key in against:
            return "another paper now says the opposite"
        if before and [row["low"], row["high"]] != before[:2]:
            was = str(before[0]) if before[0] == before[1] else f"{before[0]} to {before[1]}"
            return f"independent sources were {was}, now {support(row)}"
        return ""
    out = []
    for s in old["sections"]:
        for x in s["sentences"]:
            why = list(dict.fromkeys(r for k in x.get("keys", []) if (r := reason(k))))
            if why:
                out.append({"section": s["name"], "text": x["text"], "why": "; ".join(why)})
    if not any(s["sentences"] for s in old["sections"]):
        out += [{"section": "", "text": k.split(" ", 1)[1], "why": r} for k in old["evidence"] if (r := reason(k))]
    out += [{"section": "", "text": ev.rows[i]["said"], "why": f"new claim ({', '.join(ev.rows[i]['papers'])})"} for i in ev.usable()
            if not any(ev.keys[m] in old["evidence"] for m in ev.rows[i]["members"])]
    return out
