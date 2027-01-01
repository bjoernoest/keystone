"""The example without a model: the answers were written by hand, but every check on them is the real one."""
from __future__ import annotations

import json
import re
from importlib import resources
from pathlib import Path
from urllib.parse import unquote

from .compare import COMPARE
from .extract import CITED, ITEMS
from .review import CHECK, THEMES, WRITE


def folder() -> Path:
    return Path(str(resources.files(__package__) / "example"))


class Prepared:
    """Gives the prepared answers that belong to the text in the prompt."""

    name = "prepared answers (no model)"
    goes_to = "nowhere"

    def __init__(self, answers: dict | None = None):
        self.answers = answers or json.loads((folder() / "answers.json").read_text("utf-8"))

    def ask(self, system: str, prompt: str) -> str:
        a = self.answers
        if system == ITEMS:
            return json.dumps({k: [x for x in a[k] if x["quote"] in prompt or x.get("always")] for k in ("claims", "results", "datasets")})
        if system == CITED:
            return json.dumps(next((x["answer"] for x in a["cited"] if x["when"] in prompt), {"review": False, "datasets": []}))
        if system == COMPARE:
            asked = dict(re.findall(r"^(C\d+) (.*)$", prompt, re.M))
            return json.dumps({"checks": [{"id": i, **x["answer"]} for x in a["compare"] for i, line in asked.items()
                                          if x["claim"] in line and x["answer"]["quote"] in prompt]})
        if system in (THEMES, WRITE, CHECK):
            return json.dumps(self._review(a["review"], system, prompt))
        ids = {}
        for line in re.findall(r"^([CRD]\d+) (.*)$", prompt, re.M):
            for key, quote in a["keys"].items():
                if quote in line[1]:
                    ids.setdefault(key, line[0])
        asked = prompt.rsplit("answer for:", 1)[1]
        out: dict = {"claims": [], "results": []}
        for x in a["links"]:
            me = ids.get(x["id"])
            if me and re.search(rf"\b{me}\b", asked):
                out["claims" if me[0] == "C" else "results"].append(
                    {"id": me, "supported_by": [ids[i] for i in x.get("supported_by", []) if i in ids],
                     "same_as": ids.get(x.get("same_as")), "not_support": x.get("not_support", []),
                     "uses": [ids[i] for i in x.get("uses", []) if i in ids]})
        return json.dumps(out)


    @staticmethod
    def _review(a: dict, system: str, prompt: str) -> dict:
        ids = {quote: i for i, quote in re.findall(r"^(p\d+\.C\d+) (.*)$", prompt, re.M)}
        if system == THEMES:
            return {"themes": [{"name": n, "claims": [ids[q] for q in quotes if q in ids]} for n, quotes in a["themes"].items()]}
        if system == CHECK:
            return {"checks": [{"id": i, "holds": text not in a["wrong"], "why": a["wrong"].get(text, "")} for i, text in re.findall(r"^(s\d+) (.*)$", prompt, re.M)]}
        name = prompt.split("\n", 1)[0].removeprefix("Section: ")
        return {"sentences": [{"text": s["text"], "claims": [ids[q] for q in s["claims"] if q in ids]} for s in a["sentences"] if s["section"] == name]}


def decide(paper: dict) -> None:
    """The decisions a reader of the example would make on the possible matches."""
    text = {x["id"]: x.get("quote") or x.get("text") for k in ("claims", "papers") for x in paper[k]}
    for s in paper["suggestions"]:
        if s["kind"] == "dataset":
            s["decision"] = "same"
        elif s["kind"] == "claim":
            a, b = text[s["a"]], text[s["b"]]
            s["decision"] = "opposite" if "no cost" in a and "cost" in b else "same" if a.startswith("Deep") and b.startswith("Deep") else "different"


class PreparedWeb:
    """An invented registry for the invented references."""

    def __init__(self, answers: dict | None = None):
        self.works = (answers or json.loads((folder() / "answers.json").read_text("utf-8")))["registry"]

    def get(self, url: str) -> bytes | None:
        doi = unquote(url.rsplit("/works/", 1)[-1])
        if "/works/" in url and doi in self.works:
            return json.dumps({"message": {"DOI": doi, **self.works[doi]}}).encode()
        return b"{}" if "?" in url else None
