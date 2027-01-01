"""From a list of DOIs to one graph per paper. Each finished paper is saved, so a stopped run goes on where it was."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

from .extract import Say, chunks
from .llm import ModelError
from .lookup import Unreachable, Web, fetch_paper
from .paper import load
from .read import Draft, DraftError, read_draft
from .text import find_doi


def dois(items: list[str]) -> list[str]:
    """DOIs given directly, or in files: one or more on a line, also in BibTeX or CSV. Lines that start with # are left out."""
    out: list[str] = []
    for item in items:
        path = Path(item)
        lines = path.read_text("utf-8-sig", "replace").splitlines() if path.is_file() else [item]
        found = [find_doi(part) for line in lines if not line.lstrip().startswith("#") for part in re.split(r"[\s;]+|,(?=\s*(?:\"|https?:|doi:|10\.\d))", line, flags=re.I)]
        if not any(found):
            raise DraftError(f"no DOI in {item}" if path.is_file() else f"not a DOI and not a file: {item}")
        out += [d for d in found if d]
    return list(dict.fromkeys(out))


def folder_name(doi: str) -> str:
    return re.sub(r"[^\w.-]+", "_", doi)


def fetch(wanted: list[str], out: Path, web: Web, say: Say = lambda s: None) -> tuple[dict[str, tuple[Path, Draft, dict]], dict[str, str]]:
    """Download what is open access. Returns the papers and, for the others, the reason."""
    papers, missing = {}, {}
    for n, doi in enumerate(wanted, 1):
        path, record = out / folder_name(doi) / "paper.xml", {}
        if not path.is_file():
            say(f"Looking up {n} of {len(wanted)}: {doi}")
            try:
                got = fetch_paper(doi, web)
            except Unreachable as e:
                missing[doi] = f"{e}. Run again later"
                continue
            if isinstance(got, str):
                missing[doi] = got
                continue
            data, record = got
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            types = (record.get("pubTypeList") or {}).get("pubType") or []
            record = {"license": record.get("license") or "", "retracted": any("retracted" in str(t).lower() for t in types)}
            path.with_name("record.txt").write_text(f"license: {record['license']}\nretracted: {record['retracted']}\n", "utf-8")
        elif path.with_name("record.txt").is_file():
            lines = dict(x.split(": ", 1) for x in path.with_name("record.txt").read_text("utf-8").splitlines() if ": " in x)
            record = {"license": lines.get("license", ""), "retracted": lines.get("retracted") == "True"}
        try:
            papers[doi] = (path, read_draft(path), record)
        except DraftError as e:
            missing[doi] = str(e)
    return papers, missing


def size(draft: Draft, chunk: int) -> tuple[int, int, int]:
    """Characters, citations that were resolved, and parts to send."""
    return sum(len(p.text) for p in draft.passages), sum(bool(c.refs) for p in draft.passages for c in draft.cites(p)), len(chunks(draft.passages, chunk))


def _finished(graph: Path) -> bool:
    """A graph that lacks a part of the paper is read again, unless somebody has corrected it."""
    if not graph.is_file():
        return False
    paper = load(graph)
    corrected = any(x.get("by") == "author" for i in paper["claims"] + paper["results"] + paper["papers"] for x in i.get("supported_by", []) + i.get("uses", []))
    return corrected or not any(n.startswith("NOT ") for n in paper["notes"])


def read_all(papers: dict[str, tuple[Path, Draft, dict]], read: Callable[[str, Path, dict], dict], say: Say) -> tuple[list[Path], dict[str, str]]:
    """``read`` turns one paper into its graph. Gives up when three papers in a row fail, because then the model is gone."""
    done, failed, row = [], {}, 0
    for n, (doi, (path, draft, record)) in enumerate(papers.items(), 1):
        graph = path.with_name("paper-graph.json")
        if _finished(graph):
            say(f"Paper {n} of {len(papers)} is read already: {doi}")
        else:
            say(f"Paper {n} of {len(papers)}: {draft.title or doi}")
            try:
                read(doi, path, record)
                row = 0
            except ModelError as e:
                failed[doi] = str(e)
                row += 1
                say(f"  not read: {e}")
                if row == 3:
                    say("Three papers in a row failed, so this stops here. Run the same command again to go on.")
                    break
                continue
        done.append(graph)
    return done, failed
