"""Join the graphs of several papers. Papers are joined by DOI and datasets by accession number; everything else is only suggested."""
from __future__ import annotations

import copy
import math
import re
from collections import Counter

from .extract import _RULES, Say, _list
from .llm import Model, ModelError, ask_json
from .lookup import words
from .paper import GraphError, groups, name_key, new
from .text import clean, find_doi, short

ACCESSION = re.compile(r"\b(GSE\d{2,}|PRJ(?:NA|EB|DB|CA)\d+|[SED]RP\d{5,}|E-[A-Z]{4}-\d+|PXD\d{5,}|phs\d{6}|EGA[SD]\d{8,}|MTBLS\d+|"
                       r"GC[AF]_\d{9})(?:\.\w+)*\b")
DECISIONS = ("same", "opposite", "different")
PER_CLAIM, MOST = 3, 300

MATCH = f"""You compare claims from different research papers. {_RULES}

For each numbered pair, say how the two claims relate:
- "same": they say the same thing about the same subject under the same conditions. Different species, groups, conditions or
  outcomes are not the same.
- "opposite": about the same subject and conditions, they cannot both be true.
- "different": anything else, also when they only share a topic. Use this whenever you are not sure.

{{"pairs": [{{"id": "S1", "relation": "same"}}]}}"""


def accession(d: dict) -> str:
    """The public number of a dataset, from its name, or from its quote when that holds exactly one."""
    if d.get("accession"):
        return clean(str(d["accession"])).upper()
    names = [d["name"], *d.get("aliases", [])]
    found = {m[1].upper() for n in names for m in ACCESSION.finditer(n)} or {m[1].upper() for m in ACCESSION.finditer(d.get("quote") or "")}
    dois = {find_doi(n) for n in names} - {""}
    return next(iter(found)) if len(found) == 1 else "doi:" + next(iter(dois)) if len(dois) == 1 and not found else ""


def _doi(p: dict) -> str:
    """The DOI of a cited paper. One that was found to be wrong is not used."""
    if p.get("doi_right"):
        return p["doi_right"].lower()
    return "" if p.get("reference", {}).get("status") in ("doi-wrong", "doi-missing") else (p.get("doi") or "").lower()


def combine(graphs: list[dict], model: Model | None = None, say: Say = lambda s: None) -> dict:
    out = new(f"{len(graphs)} papers")
    out.update(sources=[], suggestions=[], model=", ".join(dict.fromkeys(g["model"] for g in graphs if g["model"])))
    seen: dict[str, str] = {}
    for n, g in enumerate(graphs, 1):
        if g.get("sources"):
            raise GraphError(f"{g['draft']} is already a combined graph: combine the graphs of the single papers")
        s = {"key": f"p{n}", "draft": g["draft"], "title": g.get("title", ""), "doi": str(g.get("doi") or "").lower(), "sha256": g["draft_sha256"],
             **{k: g[k] for k in ("retracted", "license", "reference") if g.get(k)}}
        for same in (s["doi"], s["sha256"]):
            if same and same in seen:
                raise GraphError(f"{g['draft']} and {seen[same]} are the same paper")
            seen[same] = g["draft"]
        out["sources"].append(s)
        if not s["doi"] and not s["title"]:
            out["notes"].append(f"{s['key']} ({s['draft']}) has neither a DOI nor a title, so papers that cite it were not joined to it. Add \"doi\" to its graph.")
        out["notes"] += [f"{s['key']}: {x}" for x in g["notes"] if x.startswith("NOT ")]
    numbers: dict[str, str] = {}
    for s, g in zip(out["sources"], graphs):
        _add(out, s, copy.deepcopy(g), numbers)
    by_id = {p["id"]: p for p in out["papers"]}
    for s in out["sources"]:
        p = by_id.get(s.get("paper", ""))
        results = [r for r in out["results"] if r["source"] == s["key"]]
        if p and results:  # what others cite is this paper, and here is what it rests on
            p["uses"] = [{"to": r["id"], "by": "combined"} for r in results]
        if s.get("retracted") and p:
            p["retracted"] = True
        if s.get("retracted") or (p or {}).get("retracted"):
            out["notes"].append(f"{s['key']} ({short(s['title'] or s['draft'])}) is retracted. Its results give no support.")
            for r in results:
                r["retracted"] = True
    _suggest(out, model, say)
    return out


def _add(out: dict, s: dict, g: dict, numbers: dict[str, str]) -> None:
    key = s["key"]
    ids = {x["id"]: f"{key}.{x['id']}" for k in ("claims", "results") for x in g[k]}
    for d in g["datasets"]:
        number = accession(d)
        known = numbers.get(number) if number else None
        if not known:
            known = f"D{len(out['datasets']) + 1}"
            out["datasets"].append({**d, "id": known, "sources": [], **({"accession": number} if number else {})})
            if number:
                numbers[number] = known
        merged = next(x for x in out["datasets"] if x["id"] == known)
        merged["sources"] = list(dict.fromkeys([*merged["sources"], key]))
        if name_key(d["name"]) not in map(name_key, [merged["name"], *merged.get("aliases", [])]):
            merged["aliases"] = [*merged.get("aliases", []), d["name"]]
        ids[d["id"]] = known
    for p in g["papers"]:
        doi, text = _doi(p), name_key(p["text"])
        own = next((x for x in out["sources"] if x is not s and (doi and doi == x["doi"] or len(name_key(x["title"])) >= 25 and name_key(x["title"]) in text
                                                                and not (doi and x["doi"]))), None)
        pid = ("paper:" + (own["doi"] or own["key"]) if own else "paper:" + doi if doi else "")
        hit = next((x for x in out["papers"] if x["id"] == pid or not pid and name_key(x["text"]) == text), None)
        if own:
            own["paper"] = pid
        if not hit:
            hit = {**p, "id": pid or f"paper:{key}.{p['id'].removeprefix('paper:')}", "doi": doi, "uses": [], "sources": []}
            hit.pop("reference", None)
            out["papers"].append(hit)
        _merge_paper(hit, {**p, "uses": [{**x, "to": ids[x["to"]]} for x in p["uses"]], "sources": [key]})
        ids[p["id"]] = hit["id"]
    for c in g["claims"]:
        c.update(id=ids[c["id"]], source=key, section=f"{key}, {c['section']}", passage=f"{key}.{c['passage']}")
        c["supported_by"] = _unique([{**x, "to": ids[x["to"]]} for x in c["supported_by"]])
        if c.get("same_as"):
            c["same_as"] = ids[c["same_as"]]
        out["claims"].append(c)
    for r in g["results"]:
        r.update(id=ids[r["id"]], source=key, section=f"{key}, {r['section']}", passage=f"{key}.{r['passage']}",
                 shown_in=[f"{key} {x}" for x in r.get("shown_in", [])], uses=_unique([{**x, "to": ids[x["to"]]} for x in r["uses"]]))
        out["results"].append(r)


def _unique(links: list[dict]) -> list[dict]:
    return list({x["to"]: x for x in reversed(links)}.values())[::-1]


def _merge_paper(a: dict, b: dict) -> None:
    a["uses"] = _unique(a["uses"] + b["uses"])
    a["sources"] = list(dict.fromkeys([*a.get("sources", []), *b.get("sources", [])]))
    known = [x for x in (a.get("retracted"), b.get("retracted")) if x is not None]
    a["retracted"] = any(known) if known else None
    for k in ("review", "concern"):
        if b.get(k):
            a[k] = True


# --- suggestions ----------------------------------------------------------------------------------

def _stem(w: str) -> str:
    return re.sub(r"(?:ings?|ed|es|s)$", "", w) if len(w) > 4 else w


_COMMON = set("the and that this with for from was were are our not has have had can may but more than which their these also show shows".split())


def _bag(text: str) -> set[str]:
    return {_stem(w) for w in words(re.sub(r"\[[^\]]*\]", " ", text)) if len(w) > 2 and w not in _COMMON}


def _alike(a: set[str], b: set[str], weight: dict[str, float]) -> float:
    total = math.sqrt(sum(weight[w] ** 2 for w in a) * sum(weight[w] ** 2 for w in b))
    return sum(weight[w] ** 2 for w in a & b) / total if total else 0.0


def _suggest(out: dict, model: Model | None, say: Say) -> None:
    found: list[dict] = []

    def add(kind: str, a: dict, b: dict, why: str) -> None:
        found.append({"id": f"S{len(found) + 1}", "kind": kind, "a": a["id"], "b": b["id"], "relation": "same", "why": why, "decision": None})

    data = out["datasets"]
    for i, a in enumerate(data):
        for b in data[i + 1:]:
            if set(a["sources"]) & set(b["sources"]) or a.get("accession") and b.get("accession"):
                continue  # one paper names them apart, or they have different public numbers
            names = [{name_key(n) for n in (d["name"], *d.get("aliases", []))} for d in (a, b)]
            x, y = _bag(a["name"]), _bag(b["name"])
            if names[0] & names[1]:
                add("dataset", a, b, "same name")
            elif min(len(x), len(y)) >= 2 and len(x & y) / len(x | y) >= 0.6:
                add("dataset", a, b, "similar name")
    papers = [(p, _bag(re.sub(r"\b10\.\d{4,9}/\S+|\b(19|20)\d\d\b", " ", p["text"]))) for p in out["papers"]]
    for i, (a, x) in enumerate(papers):
        for b, y in papers[i + 1:]:
            if min(len(x), len(y)) >= 5 and len(x & y) / min(len(x), len(y)) >= 0.8:
                add("paper", a, b, "similar reference, such as a preprint and its journal version")
    found += _claim_pairs(out, len(found), model, say)
    out["suggestions"] = found


def _claim_pairs(out: dict, n: int, model: Model | None, say: Say) -> list[dict]:
    top = groups(out)
    claims = [c for c in out["claims"] if top[c["id"]] == c["id"]]
    bags = {c["id"]: _bag(c["quote"]) for c in claims}
    count = Counter(w for b in bags.values() for w in b)
    weight = {w: math.log(1 + len(bags) / k) for w, k in count.items()}
    near: dict[str, list[tuple[float, int, int]]] = {c["id"]: [] for c in claims}
    for i, a in enumerate(claims):
        for j in range(i + 1, len(claims)):
            b = claims[j]
            if a["source"] != b["source"] and (s := _alike(bags[a["id"]], bags[b["id"]], weight)) >= (0.2 if model else 0.35):
                near[a["id"]].append((-s, i, j))
                near[b["id"]].append((-s, i, j))
    pairs = sorted({x for v in near.values() for x in sorted(v)[:PER_CLAIM]})
    if len(pairs) > MOST:
        out["notes"].append(f"Only the {MOST} most similar pairs of claims are suggested, of {len(pairs)}.")
        pairs = pairs[:MOST]
    found = [{"id": f"S{n + k}", "kind": "claim", "a": claims[i]["id"], "b": claims[j]["id"], "relation": "same", "why": "similar words", "decision": None}
             for k, (_, i, j) in enumerate(pairs, 1)]
    if not model or not found:
        if claims and not model:
            out["notes"].append("Claims were compared by their words only. The same claim in other words is not found without --llm.")
        return found
    quote, kept = {c["id"]: c["quote"] for c in claims}, []
    for k in range(0, len(found), 20):
        batch = found[k:k + 20]
        say(f"Comparing claims, part {k // 20 + 1} of {(len(found) + 19) // 20}")
        text = "\n".join(f"{s['id']}\n  one paper: {quote[s['a']]}\n  another paper: {quote[s['b']]}" for s in batch)
        try:
            said = {str(a.get("id")): a.get("relation") for a in _list(ask_json(model, MATCH, f"<text>\n{text.replace('</text>', '')}\n</text>", say), "pairs")}
        except ModelError as e:
            out["notes"].append(f"Pairs {batch[0]['id']} to {batch[-1]['id']} were compared by their words only: {e}")
            kept += batch
            continue
        for s in batch:
            if said.get(s["id"]) in ("same", "opposite"):
                kept.append({**s, "relation": said[s["id"]], "why": "proposed by the model"})
    return kept


# --- decisions ------------------------------------------------------------------------------------

def _keys(paper: dict) -> dict[str, str]:
    """A name for every item that stays the same when papers are added."""
    source = {s["key"]: s["doi"] or s["sha256"] or s["draft"] for s in paper["sources"]}
    return ({c["id"]: f"{source[c['source']]} {c['quote']}" for c in paper["claims"]}
            | {d["id"]: "data " + (d.get("accession") or " ".join(sorted(source[s] for s in d["sources"][:1])) + " " + name_key(d["name"])) for d in paper["datasets"]}
            | {p["id"]: "paper " + name_key(p["text"]) for p in paper["papers"]})


def carry_over(old: dict, fresh: dict) -> tuple[int, int]:
    """Take decisions from an earlier combined graph. Returns how many were kept and how many no longer fit."""
    a, b = _keys(old), _keys(fresh)
    back: dict[str, str] = {v: k for k, v in b.items()}
    here = {frozenset((b[s["a"]], b[s["b"]])): s for s in fresh["suggestions"]}
    kept = lost = 0
    for s in old["suggestions"]:
        if not s.get("decision"):
            continue
        pair = frozenset((a[s["a"]], a[s["b"]]))
        if pair in here:
            here[pair]["decision"] = s["decision"]
        elif len(pair) == 2 and all(k in back for k in pair):  # decided before, but not suggested this time
            fresh["suggestions"].append({**s, "id": f"S{len(fresh['suggestions']) + 1}x", "a": back[a[s["a"]]], "b": back[a[s["b"]]]})
        else:
            lost += 1
            continue
        kept += 1
    return kept, lost


def merged(paper: dict, cautious: bool = False) -> dict[str, str]:
    """Dataset or cited paper -> the one that stands for it. ``cautious`` also joins what nobody has decided yet."""
    parent = {x["id"]: x["id"] for k in ("datasets", "papers") for x in paper[k]}

    def top(x: str) -> str:
        while parent[x] != x:
            x = parent[x]
        return x
    for s in paper.get("suggestions", []):
        if s["kind"] != "claim" and (s["decision"] == "same" or cautious and not s["decision"]):
            a, b = top(s["a"]), top(s["b"])
            parent[b] = a
            parent[a] = a
    return {x: top(x) for x in parent}


def resolve(paper: dict, cautious: bool = False) -> dict:
    """The graph with the decisions applied. A graph of one paper comes back as it is."""
    if not paper.get("suggestions"):
        return paper
    paper, to = copy.deepcopy(paper), merged(paper, cautious)
    for item in paper["results"] + paper["papers"]:
        item["uses"] = _unique([{**x, "to": to.get(x["to"], x["to"])} for x in item["uses"]])
    for c in paper["claims"]:
        c["supported_by"] = _unique([{**x, "to": to.get(x["to"], x["to"])} for x in c["supported_by"]])
    by_id = {p["id"]: p for p in paper["papers"]}
    for p in paper["papers"]:
        if to[p["id"]] != p["id"]:
            _merge_paper(by_id[to[p["id"]]], p)
    for k in ("datasets", "papers"):
        paper[k] = [x for x in paper[k] if to[x["id"]] == x["id"]]
    claims = {c["id"]: c for c in paper["claims"]}
    for s in paper["suggestions"]:
        if s["kind"] == "claim" and s["decision"] == "same":
            top = groups(paper)
            if top[s["a"]] != top[s["b"]]:
                claims[top[s["b"]]].update(same_as=top[s["a"]], same_as_checked=True)
    return paper


def check(paper: dict) -> None:
    """The parts of a combined graph that people edit by hand."""
    ids = {"claim": "claims", "dataset": "datasets", "paper": "papers"}
    known = {k: {x["id"] for x in paper[v]} for k, v in ids.items()}
    for s in paper.get("suggestions", []):
        if not isinstance(s, dict) or s.get("kind") not in ids or not {s.get("a"), s.get("b")} <= known[s["kind"]]:
            raise GraphError(f"suggestion {s.get('id') if isinstance(s, dict) else s!r} points to something that is not in the graph")
        if s.setdefault("decision", None) not in (None, *DECISIONS) or s["decision"] == "opposite" and s["kind"] != "claim":
            raise GraphError(f"{s.get('id')}: the decision must be same, different{', opposite' if s['kind'] == 'claim' else ''} or empty")


def source_names(paper: dict) -> dict[str, str]:
    return {s["key"]: short(s["title"] or s["draft"], 100) for s in paper.get("sources", [])}
