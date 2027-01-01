"""The report: one Markdown page, and one HTML page with the graph. Neither loads anything from the web."""
from __future__ import annotations

import json
from importlib import resources

from .text import short

CLAIM_LIMITS = ("Links between claims and evidence are the model's proposals until you confirm them. "
                "The scores count separate sources of evidence. They do not say whether a claim is true.")


def support(row: dict) -> str:
    low, high = row["low"], row["high"]
    if not row["evidence"]:
        return "none found"
    return str(high) if low == high else f"{low} to {high}"


def markdown(paper: dict, result: dict) -> str:
    out = [f"# What {paper['draft']} rests on", ""]
    unread = [n for n in paper["notes"] if n.startswith("NOT ")]
    if unread:
        out += ["**This report is incomplete.**", "", *[f"- {n}" for n in unread], ""]
    out += [f"{len(result['claims'])} claims, {len(paper['results'])} results, {len(paper['datasets'])} datasets, "
            f"{len(paper['papers'])} cited papers. Read by {paper['model'] or 'hand'}.", "", CLAIM_LIMITS, ""]
    if result["unchecked_links"]:
        out += [f"{result['unchecked_links']} links are not confirmed yet.", ""]
    out += [f"## Look at these first ({len(result['findings'])})", ""]
    quotes = {x["id"]: x.get("quote") or x.get("text") or x.get("name") for k in ("claims", "results", "datasets", "papers")
              for x in paper[k]}
    for f in result["findings"]:
        first = f["ids"][0] if f["ids"] else ""
        out.append(f"- **{f['title']}**" + (f" ({first}): \u201c{quotes[first]}\u201d" if first and f["kind"] not in ("number", "changed") else ""))
        out.append(f"  {f['text']}")
    if not result["findings"]:
        out.append("Nothing was flagged.")
    out += ["", "## What carries the most weight", ""]
    for k in result["keystones"][:5]:
        out.append(f"- **{short(k['name'], 160)}** ({k['kind'].lower()}): without it, {k['targets_affected']} "
                   f"claim{'s lose' if k['targets_affected'] != 1 else ' loses'} support ({', '.join(k['targets'])}).")
    if not result["keystones"]:
        out.append("No single result, dataset or cited paper stands out.")
    out += ["", "## Claims", "", "Independent sources: a range means the data behind some evidence is unknown.", "",
            "| | Claim | Stated in | Pieces of evidence | Independent sources |", "|---|---|---|---|---|"]
    for r in result["claims"]:
        where = ", ".join(dict.fromkeys(r["stated_in"]))
        out.append(f"| {r['id']} | {r['quote'].replace('|', '/')} | {where} | {len(r['evidence'])} | {support(r)} |")
    out += _citations(paper)
    notes = [n for n in paper["notes"] if n not in unread]
    if result["unused_results"]:
        notes.append(f"Results no claim was linked to: {', '.join(result['unused_results'])}.")
    if paper["rejected"]:
        notes.append(f"Thrown away from the model's answers: {len(paper['rejected'])}, because the text does not say it word for word.")
    judged = [(short(p["text"]), x["to"]) for p in paper["papers"] for x in p["uses"] if x.get("match")]
    notes += [f"Judged by the model to be the same data as {d}, please check: {t}" for t, d in judged]
    unknown = sum(not p["uses"] for p in paper["papers"])
    if unknown:
        notes.append(f"The data behind {unknown} of {len(paper['papers'])} cited papers is unknown.")
    unchecked = sum(p.get("retracted") is None for p in paper["papers"])
    if unchecked:
        notes.append(f"{unchecked} cited papers were not checked for retraction.")
    return "\n".join(out + (["", "## Limits of this run", "", *[f"- {n}" for n in notes]] if notes else [])) + "\n"


def _citations(paper: dict) -> list[str]:
    """What the cited papers say, next to what they are cited for."""
    names = {p["id"]: p["text"] for p in paper["papers"]}
    checked = [(c, x) for c in paper["claims"] for x in c["supported_by"] if x.get("check")]
    if not checked:
        return []
    out = ["", "## Citations compared with the cited papers", "", "The verdicts are the model's. The quoted sentences are from the cited papers, "
           "word for word.", ""]
    for c, x in checked:
        k = x["check"]
        verdict = {"supported": "says so", "different": "says something different", "contradicted": "contradicts it"}.get(k["verdict"], "could not check")
        says = f"\u201c{k['quote']}\u201d ({k['where']}, {k['read']})" if k.get("quote") else k.get("why", "") + "."
        out.append(f"- {c['id']} and {short(names[x['to']])}: **{verdict}**. {says}" + (f" {k['difference']}" if k.get("difference") else ""))
    return out


def html(paper: dict, result: dict) -> str:
    data = json.dumps({"paper": paper, "result": result, "limits": CLAIM_LIMITS}, ensure_ascii=False)
    data = data.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return (resources.files(__package__) / "report.html").read_text("utf-8").replace("/*DATA*/null", data, 1)
