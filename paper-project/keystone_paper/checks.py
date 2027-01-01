"""Findings and scores. Everything here is computed from the graph and the draft; the same input gives the same output."""
from __future__ import annotations

from keystone import blast_radius, independent_support, keystones

from .paper import DEPENDS, KNOWN, POSSIBLE, build, failed, groups
from .read import Draft
from .text import numbers, sentence_span, short


def score(paper: dict, draft: Draft | None = None) -> dict:
    """Everything the report shows."""
    g, flat = build(paper), build(paper, flat=True)
    try:
        return _score(paper, draft, g, flat)
    finally:
        g.close()
        flat.close()


def _score(paper: dict, draft: Draft | None, g, flat) -> dict:
    top = groups(paper)
    members: dict[str, list[dict]] = {}
    for c in paper["claims"]:
        members.setdefault(top[c["id"]], []).append(c)
    papers = {p["id"]: p for p in paper["papers"]}
    edges = {(e["src"], e["dst"]) for e in g.edges("SUPPORTED_BY")}
    findings: list[dict] = []

    def find(kind: str, title: str, text: str, *ids: str) -> None:
        findings.append({"kind": kind, "title": title, "text": text, "ids": list(ids)})

    rows = []
    circles: set[frozenset] = set()
    for cid, same in members.items():
        up = g.python_upstream([cid], "SUPPORTED_BY") - {cid}
        evidence = sorted(x for x in up if x not in top)
        low = independent_support(flat, cid, KNOWN)
        high = independent_support(flat, cid, POSSIBLE)
        direct = sorted(b for a, b in edges if a == cid)
        cited = {x["to"] for c in same for x in c["supported_by"] if x["to"] in papers}
        retracted = sorted(x for x in cited if papers[x].get("retracted"))
        main = any(c["role"] in ("abstract", "discussion", "conclusion") for c in same)
        rows.append({"id": cid, "quote": next(c for c in same if c["id"] == cid)["quote"], "stated_in": [c["section"] for c in same],
                     "members": [c["id"] for c in same], "main": main, "direct": direct, "evidence": evidence,
                     "low": max(low.lines, min(1, high.lines)), "high": high.lines, "data": low.roots,
                     "unknown": [x for x in evidence if x in high.roots]})
        if retracted:
            find("retracted", "Rests on a retracted paper", "Cites " + "; ".join(short(papers[x]["text"], 110) for x in retracted)
                 + ". It is not counted as support.", cid, *retracted)
        wrong = [(c, x) for c in same for x in c["supported_by"] if failed(x) and x["to"] not in retracted]
        for c, x in wrong:
            k, left = x["check"], len(evidence)
            find(k["verdict"], "The cited paper contradicts this" if k["verdict"] == "contradicted" else "The cited paper says something different",
                 f"{short(papers[x['to']]['text'])} says: \u201c{k['quote']}\u201d ({k['where']}, {k['read']}). "
                 + (k["difference"].rstrip(".") + ". " if k.get("difference") else "")
                 + f"Not counted as support; {left or 'no'} other piece{'s' if left != 1 else ''} of evidence left.", c["id"], x["to"])
        for c in same:
            for x in c["supported_by"]:
                if x.get("check", {}).get("numbers") and not failed(x):
                    find("cited-number", f"{', '.join(x['check']['numbers'])} is not in the cited paper",
                         f"The full text of {short(papers[x['to']]['text'])} does not hold this number.", c["id"], x["to"])
        background = all(c["role"] in ("introduction", "methods", "other") for c in same)
        if not direct and not retracted and not wrong:
            if background:
                find("uncited", "Statement without a source", "No citation and no result of this paper stands behind it.", cid)
            else:
                find("unsupported", "No evidence found for this claim",
                     "No result in the draft and no citation was linked to it. Either the evidence is missing, or the link is: "
                     "check which.", cid)
        elif direct and not evidence and frozenset({cid, *up}) not in circles:
            circles.add(frozenset({cid, *up}))
            find("circular", "Supported only by other claims",
                 "Following its support leads to " + ", ".join(sorted(up)) + " and never to a result or a cited paper.", cid, *sorted(up))
        if len(evidence) >= 2 and high.lines == 1 and papers.keys() & set(evidence):
            what = next((d["name"] for d in paper["datasets"] if d["id"] in high.roots), None)
            find("one-source", f"{len(evidence)} pieces of evidence, one source",
                 f"All of it comes from {what or 'the same evidence'}. It counts once, not {len(evidence)} times.", cid, *evidence)
        elif len(evidence) > high.lines >= 2 and papers.keys() & set(evidence):
            find("shared-source", f"{len(evidence)} pieces of evidence, at most {high.lines} independent",
                 "Some of it rests on the same data.", cid, *evidence)
        reviews = [x for x in evidence if x in papers and papers[x].get("review")]
        if reviews and len(reviews) == len(evidence):
            find("review", "Only reviews behind this claim",
                 "A review repeats findings of other papers. Cite the original studies.", cid, *reviews)
        concern = [x for x in evidence if x in papers and papers[x].get("concern")]
        if concern:
            find("concern", "A cited paper carries an expression of concern", papers[concern[0]]["text"][:140], cid, *concern)
    for p in papers.values():
        if p.get("retracted") and not any(p["id"] in f["ids"] for f in findings):
            find("retracted", "A retracted paper is cited", short(p["text"], 140), p["id"])
    for p in papers.values():
        r = p.get("reference", {})
        if title := {"doi-wrong": "The DOI belongs to another paper", "doi-missing": "This DOI does not exist",
                     "not-found": "Reference not found", "details": "Details of a reference differ"}.get(r.get("status")):
            more = ["registered: " + r["registered"]] if r.get("registered") else []
            if r["status"] == "not-found":
                more = ["Crossref has no paper that fits. Books, theses and older papers are often missing there, so look it up by hand"]
            find("reference", title, "; ".join(r["problems"] + more) + ("." if r["problems"] + more else ""), p["id"])
    if paper.get("citations_without_reference"):
        find("missing-reference", "Citations without an entry in the reference list", ", ".join(paper["citations_without_reference"]))
    if draft:
        findings += _numbers(paper, draft) + _gone(paper, draft)
    targets = [r["id"] for r in rows if r["high"]]
    names = {d["id"]: d["name"] for d in paper["datasets"]}
    ranked = [{**r.as_dict(), "name": names.get(r.node, r.text)} for r in
              keystones(flat, targets=targets, candidates=[d["id"] for d in paper["datasets"]] + list(papers) +
                        [r["id"] for r in paper["results"]], policy=POSSIBLE, limit=8)]
    order = ["retracted", "contradicted", "different", "reference", "cited-number", "unsupported", "circular", "number", "one-source", "shared-source", "review", "concern", "uncited",
             "missing-reference", "changed"]
    main = {r["id"] for r in rows if r["main"]}
    findings.sort(key=lambda f: (order.index(f["kind"]), not main & set(f["ids"])))
    used = {b for _, b in edges}
    return {"claims": rows, "findings": findings, "keystones": ranked,
            "unused_results": [r["id"] for r in paper["results"] if r["id"] not in used],
            "unchecked_links": sum(x.get("by") == "model" for i in paper["claims"] + paper["results"] + paper["papers"]
                                   for x in i.get("supported_by", []) + i.get("uses", []))
            + sum(bool(c.get("same_as")) and not c.get("same_as_checked") for c in paper["claims"])}


def _numbers(paper: dict, draft: Draft) -> list[dict]:
    """Numbers in the abstract that stand nowhere else in the draft, allowing for rounding."""
    body = [n for p in draft.passages if p.role != "abstract" for n in numbers(p.text, draft.cites(p))]
    if not body:
        return []
    by_id = {r["id"]: r for r in paper["results"]}
    out = []
    for p in draft.passages:
        if p.role != "abstract":
            continue
        for n in numbers(p.text, draft.cites(p)):
            if (n.value <= 1 and not n.decimals and not n.percent) or any(n.agrees(b) for b in body):
                continue
            a, b = sentence_span(p.text, n.start, n.start + 1)
            claim = next((c for c in paper["claims"] if c["passage"] == p.id and c["quote"] in p.text[a:b]), None)
            linked = [by_id[x["to"]] for x in claim["supported_by"] if x["to"] in by_id] if claim else []
            text = f"\u201c{p.text[a:b]}\u201d"
            if linked:
                text += " The linked result says: " + " / ".join(f"\u201c{r['quote']}\u201d" for r in linked[:2])
            out.append({"kind": "number", "title": f"{n.raw} is in the abstract and nowhere else", "text": text,
                        "ids": ([claim["id"]] if claim else []) + [r["id"] for r in linked[:2]]})
    return out


def _gone(paper: dict, draft: Draft) -> list[dict]:
    gone = [x for x in paper["claims"] + paper["results"] if not draft.locate(x["quote"])]
    return [{"kind": "changed", "title": "The draft no longer says this", "text": f"\u201c{x['quote']}\u201d ({x['section']})",
             "ids": [x["id"]]} for x in gone]


def recheck(paper: dict, changed: list[str]) -> dict:
    """Which sentences need another look when a figure, dataset, result or cited paper changes."""
    g = build(paper)
    try:
        top = groups(paper)
        names = {n["id"].casefold(): n["id"] for n in g.nodes()}
        for n in g.nodes():
            names.setdefault(str(n.get("text", "")).casefold(), n["id"])
            if n["id"].startswith(("fig:", "paper:")):
                names.setdefault(n["id"].split(":", 1)[1].casefold(), n["id"])
        names.update({c.casefold(): t for c, t in top.items()})
        start = []
        for x in changed:
            key = " ".join(x.split()).casefold()
            key = key.replace("fig. ", "figure ").replace("fig ", "figure ")
            if key not in names:
                raise KeyError(x)
            start.append(names[key])
        hit: dict[str, list[str]] = {}
        for node in dict.fromkeys(start):
            for t in blast_radius(g, node, target_kinds=("Claim", "Result"), policy=DEPENDS).targets + [node]:
                hit.setdefault(t, []).append(node)
        items = [{**x, "because": hit[top.get(x["id"], x["id"])]} for x in paper["claims"] + paper["results"]
                 if top.get(x["id"], x["id"]) in hit]
        return {"changed": start, "sentences": items}
    finally:
        g.close()
