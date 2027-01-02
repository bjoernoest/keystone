"""The paper graph as a JSON file that authors can read and correct, and its form in Keystone's core.

    Claim --SUPPORTED_BY--> Claim | Result | Paper      Result, Paper --USES--> Dataset      Result --SHOWN_IN--> Figure
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from keystone import EvidenceGraph, Policy

from .text import clean

FORMAT = 1
NODE_LISTS = {"claims": "Claim", "results": "Result", "datasets": "Dataset", "papers": "Paper"}


class GraphError(ValueError):
    """The graph file cannot be used."""


def new(name: str, sha256: str = "", model: str = "") -> dict:
    return {"format": FORMAT, "draft": name, "draft_sha256": sha256, "model": model, "claims": [], "results": [],
            "datasets": [], "papers": [], "rejected": [], "notes": []}


def name_key(name: str) -> str:
    """Two spellings of one dataset name are the same when only case, spacing, punctuation or a leading "the" differ."""
    return re.sub(r"[\W_]+", "", re.sub(r"^(the|our)\s+", "", clean(name).casefold()))


def dataset_for(paper: dict, name: str) -> dict | None:
    return next((d for d in paper["datasets"] if name_key(name) in map(name_key, [d["name"], *d.get("aliases", [])])), None)


def link(to: str, by: str, note: str = "") -> dict:
    return {"to": to, "by": by, **({"note": note} if note else {})}


def failed(x: dict) -> bool:
    """A citation that did not hold when it was compared with the cited paper. An author's confirmation overrules the check."""
    return x.get("by") != "author" and x.get("check", {}).get("verdict") in ("different", "contradicted")


def validate(paper: object) -> dict:
    """Checks a file that people edit by hand, and says exactly what is wrong."""
    if not isinstance(paper, dict) or paper.get("format") != FORMAT:
        raise GraphError("not a paper graph of this version")
    kinds: dict[str, str] = {}
    for key, kind in NODE_LISTS.items():
        if not isinstance(paper.get(key), list):
            raise GraphError(f"'{key}' must be a list")
        for item in paper[key]:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
                raise GraphError(f"every item in '{key}' needs an id")
            if item["id"] in kinds:
                raise GraphError(f"id used twice: {item['id']}")
            kinds[item["id"]] = kind
    need = {"Claim": "quote", "Result": "quote", "Dataset": "name", "Paper": "text"}
    allowed = {"supported_by": ("Claim", "Result", "Paper"), "uses": ("Dataset", "Result")}
    for key, kind in NODE_LISTS.items():
        for item in paper[key]:
            if not isinstance(item.get(need[kind]), str) or not item[need[kind]].strip():
                raise GraphError(f"{item['id']} needs '{need[kind]}'")
            for rel, targets in allowed.items():
                links = item.setdefault(rel, []) if (rel == "supported_by") == (kind == "Claim") and kind != "Dataset" else item.get(rel, [])
                if not isinstance(links, list):
                    raise GraphError(f"{item['id']}: '{rel}' must be a list")
                for i, x in enumerate(links):
                    if isinstance(x, str):  # a hand edit may give just the id
                        x = links[i] = link(x, "author")
                    if (not isinstance(x, dict) or kinds.get(x.get("to")) not in targets
                            or kinds[x["to"]] == "Result" and kind == "Result"):
                        raise GraphError(f"{item['id']}: '{rel}' points to {x.get('to') if isinstance(x, dict) else x!r}, "
                                         f"which is not a known {' or '.join(t.lower() for t in (targets if kind != 'Result' else targets[:1]))}")
                    if not isinstance(x.get("check", {}), dict):
                        raise GraphError(f"{item['id']}: 'check' must be an object")
            same = item.get("same_as")
            if same and (kind != "Claim" or kinds.get(same) != "Claim"):
                raise GraphError(f"{item['id']}: 'same_as' points to {same!r}, which is not a claim")
    for key in ("rejected", "notes"):
        paper.setdefault(key, [])
    if paper.get("sources"):
        from .combine import check
        check(paper)
    return paper


def load(path: str | Path) -> dict:
    try:
        return validate(json.loads(Path(path).read_text("utf-8")))
    except (OSError, ValueError) as e:
        raise GraphError(f"{path}: {e}") from e


def save(paper: dict, path: str | Path) -> None:
    Path(path).write_text(json.dumps(paper, indent=2, ensure_ascii=False) + "\n", "utf-8")


def groups(paper: dict) -> dict[str, str]:
    """Claim id -> id that stands for it. A claim repeated in the abstract and the discussion is one claim."""
    parent = {c["id"]: c["id"] for c in paper["claims"]}

    def top(x: str) -> str:
        while parent[x] != x:
            x = parent[x]
        return x

    for c in paper["claims"]:
        if c.get("same_as"):
            a, b = top(c["id"]), top(c["same_as"])
            if a != b:
                parent[a] = b
    return {x: top(x) for x in parent}


# What counts as the end of a line of evidence. KNOWN: only data that is named. POSSIBLE: also evidence whose data is
# unknown, each as if it were independent. The truth lies between the two.
_EDGES = {"support_edges": ("SUPPORTED_BY",), "ancestry_edges": ("USES",), "dynamic_edges": (), "target_kinds": ("Claim",)}
KNOWN = Policy(root_kinds=("Dataset",), **_EDGES)
POSSIBLE = Policy(root_kinds=("Dataset", "Paper", "Result"), **_EDGES)
DEPENDS = Policy(support_edges=("SUPPORTED_BY", "SHOWN_IN"), ancestry_edges=("USES",), dynamic_edges=(),
                 target_kinds=("Claim",), root_kinds=("Dataset", "Figure"))


class InMemory(EvidenceGraph):
    """A Keystone graph without a database, for scoring. The core's functions read it like any other graph.

    It is filled once and then only read, so the analysis cache needs no new hash of the whole graph for every question.
    """

    def __init__(self) -> None:
        self._version, self._adj_cache, self._analysis_cache = 0, None, {}
        self._nodes_cache: dict[str, dict] = {}
        self._index: dict[tuple[str, str, str], dict] = {}

    def close(self) -> None:
        pass

    def add_node(self, node_id: str, kind: str = "Node", **props) -> str:
        self._nodes_cache[node_id] = {"id": node_id, "kind": kind, **props}
        return node_id

    def add_edge(self, src: str, rel: str, dst: str, **props) -> None:
        self._index[(src, rel, dst)] = {"src": src, "rel": rel, "dst": dst, **props}

    def edges(self, rel: str | None = None) -> list[dict]:
        return [e for e in self._index.values() if not rel or e["rel"] == rel]

    def analysis_fingerprint(self) -> str:
        return "filled once"

    def behind(self, node: str, policy: Policy) -> "InMemory":
        """Only ``node`` and what it rests on. That is all its score depends on."""
        part, todo, adj = InMemory(), [node], self.adjacency({*policy.support_edges, *policy.ancestry_edges})
        while todo:
            cur = todo.pop()
            if cur not in part._nodes_cache:
                part._nodes_cache[cur] = self._nodes_cache[cur]
                for to, e in adj.get(cur, []):
                    part._index[(cur, e["rel"], to)] = e
                    todo.append(to)
        return part


def build(paper: dict, path: str | None = ":memory:", flat: bool = False) -> EvidenceGraph:
    """Load the paper into Keystone. A retracted paper is kept as a node but gives no support, and so is a citation that failed.

    ``flat`` links each claim straight to the results and papers it reaches through other claims. Scores use that form:
    a claim that follows from a well supported claim has all of its evidence, not one line through it.
    With ``path`` None no database is opened.
    """
    g = InMemory() if path is None else EvidenceGraph(path)
    top = groups(paper)
    for c in paper["claims"]:
        if top[c["id"]] == c["id"]:
            g.add_node(c["id"], "Claim", text=c["quote"])
    for r in paper["results"]:
        g.add_node(r["id"], "Result", text=r["quote"])
    for d in paper["datasets"]:
        g.add_node(d["id"], "Dataset", text=d["name"])
    for p in paper["papers"]:
        g.add_node(p["id"], "Paper", text=p["text"], retracted=bool(p.get("retracted")))
    figures: dict[str, str] = {}
    for r in paper["results"]:
        for label in r.get("shown_in", []):
            if label not in figures:
                figures[label] = g.add_node("fig:" + label, "Figure", text=label)
            g.add_edge(r["id"], "SHOWN_IN", figures[label], evidence=r["quote"])
    retracted = {p["id"] for p in paper["papers"] + paper["results"] if p.get("retracted")}
    support: dict[str, dict[str, tuple[str, str]]] = {t: {} for t in top.values()}
    for c in paper["claims"]:
        for x in c["supported_by"]:
            to = top.get(x["to"], x["to"])
            if to != top[c["id"]] and to not in retracted and not failed(x):
                support[top[c["id"]]].setdefault(to, (c["quote"], x.get("by", "author")))
    for cid, direct in support.items():
        reach, todo = dict(direct), [x for x in direct if x in support] if flat else []
        while todo:
            for to, why in support[todo.pop()].items():
                if to not in reach and to != cid:
                    reach[to] = why
                    todo += [to] if to in support else []
        for to, (quote, by) in reach.items():
            if not (flat and to in support):
                g.add_edge(cid, "SUPPORTED_BY", to, evidence=quote, stated_by=by)
    for item in paper["results"] + paper["papers"]:
        for x in item["uses"]:
            g.add_edge(item["id"], "USES", x["to"], evidence=x.get("note") or item.get("quote") or item["text"],
                       stated_by=x.get("by", "author"))
    return g
