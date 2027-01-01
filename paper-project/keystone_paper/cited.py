"""Cited papers: match files in a folder to references, and ask Crossref about retractions when the user wants that."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

from .paper import name_key
from .read import Draft, DraftError, read_cited
from .text import find_doi

KINDS = (".pdf", ".docx", ".tex", ".md", ".markdown", ".txt")


def match(folder: Path, papers: list[dict], say: Callable[[str], None] = lambda s: None) -> tuple[list[tuple[dict, Draft]], list[str]]:
    """Pairs of (cited paper, its text). A file is matched by name, DOI or title; one that fits none is reported."""
    pairs, problems = [], []
    for path in sorted(p for p in folder.iterdir() if p.suffix.lower() in KINDS):
        try:
            text = read_cited(path)
        except (DraftError, OSError) as e:
            problems.append(str(e))
            continue
        head = " ".join(p.text for p in text.passages[:6])[:3000]
        heads = [name_key(x) for x in [text.passages[0].section, *(p.text[:300] for p in text.passages[:4])]]
        doi, stem = find_doi(head), name_key(path.stem)
        hit = (next((p for p in papers if name_key(p["id"].split(":", 1)[1]) == stem), None)
               or next((p for p in papers if doi and p.get("doi") == doi), None)
               or next((p for p in papers if any(len(h) >= 25 and h in name_key(p["text"]) for h in heads)), None))
        if hit and not any(p is hit for p, _ in pairs):
            pairs.append((hit, text))
        else:
            problems.append(f"{path.name}: " + ("a second file for " + hit["id"] if hit else "fits no cited reference; "
                            "name the file after the reference key or number, such as " + (papers[0]["id"][6:] if papers else "ref1")))
    for p in problems:
        say("  " + p)
    return pairs, problems


def _fetch(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "keystone-paper (https://github.com/bjoernoest/keystone)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


_WITHDRAWN = ("retraction", "withdrawal", "removal")


def check_retractions(paper: dict, fetch: Callable[[str], dict] = _fetch, say: Callable[[str], None] = lambda s: None) -> None:
    """Sends the DOIs of the references, and nothing else, to api.crossref.org."""
    failed = 0
    for p in paper["papers"]:
        if not p.get("doi") or p.get("retracted"):
            continue
        try:
            work = fetch("https://api.crossref.org/works/" + urllib.parse.quote(p["doi"], safe=""))["message"]
        except urllib.error.HTTPError as e:
            if e.code != 404:
                failed += 1
            continue
        except (OSError, ValueError, KeyError, TypeError):
            failed += 1
            if failed == 3 and all(x.get("retracted") is None for x in paper["papers"]):
                break  # no connection: do not wait for every reference
            continue
        kinds = [str(u.get("type", "")) for u in work.get("updated-by") or []]
        p["retracted"] = any(k in _WITHDRAWN for k in kinds)
        if "expression_of_concern" in kinds:
            p["concern"] = True
        if p["retracted"]:
            say(f"  retracted: {p['text'][:90]}")
    unknown = sum(p.get("retracted") is None for p in paper["papers"])
    if unknown:
        paper["notes"].append(f"Retractions: no answer for {unknown} of {len(paper['papers'])} cited papers"
                              f"{' (Crossref could not be reached)' if failed else ' (no DOI, or unknown to Crossref)'}.")
