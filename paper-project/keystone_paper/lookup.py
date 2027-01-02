"""Look up references in public registries, and find the text of cited papers. Only DOIs and reference entries are sent."""
from __future__ import annotations

import html
import json
import re
import time
import unicodedata
import urllib.error
import urllib.request
from typing import Protocol
from urllib.parse import quote, urlencode

from .jats import jats
from .read import Draft, _Builder
from .text import clean, find_doi

TEXT_HOSTS = "www.ebi.ac.uk (Europe PMC) and eutils.ncbi.nlm.nih.gov (PubMed Central)"
HOSTS = "api.crossref.org, doi.org, " + TEXT_HOSTS
NCBI = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pmc&tool=keystone-paper&id="
EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest"
MAX_BYTES = 30_000_000


class Unreachable(OSError):
    """The service gave no answer. This says nothing about the reference."""


class Web(Protocol):
    def get(self, url: str) -> bytes | None:
        """The answer, or None when the service says there is no such record."""


class PublicWeb:
    def __init__(self, pause: float = 0.15):
        self.pause = pause
        self.failures: dict[str, int] = {}

    def get(self, url: str) -> bytes | None:
        host = url.split("/")[2]
        if self.failures.get(host, 0) >= 3:  # do not wait for every reference when a service is down
            raise Unreachable(f"{host} does not answer")
        req = urllib.request.Request(url, headers={"User-Agent": "keystone-paper (https://github.com/bjoernoest/keystone)"})
        for attempt in range(3):
            time.sleep(self.pause)
            try:
                with urllib.request.urlopen(req, timeout=40) as r:
                    data = r.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    raise Unreachable(f"the answer of {host} is too large")
                self.failures[host] = 0
                return data
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    self.failures[host] = 0
                    return None
                if e.code in (429, 500, 502, 503, 504) and attempt < 2:
                    wait = e.headers.get("Retry-After", "")
                    time.sleep(min(int(wait), 30) if wait.isdigit() else 2 * (attempt + 1))
                    continue
                problem = f"{host} answered {e.code}"
            except Unreachable:
                raise
            except OSError as e:
                problem = f"{host}: {getattr(e, 'reason', e)}"
            self.failures[host] = self.failures.get(host, 0) + 1
            raise Unreachable(problem)
        raise Unreachable(f"{host} does not answer")


def _json(web: Web, url: str) -> dict | None:
    data = web.get(url)
    if data is None:
        return None
    try:
        value = json.loads(data)
    except ValueError as e:
        raise Unreachable(f"unexpected answer from {url.split('/')[2]}") from e
    return value if isinstance(value, dict) else {}


# --- is the reference real and right? -------------------------------------------------------------

def _plain(text: object) -> str:
    return clean(html.unescape(re.sub(r"<[^>]+>", " " if "<jats" in str(text) else "", str(text or ""))))


def words(text: str) -> list[str]:
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return re.findall(r"[^\W_]+", text.casefold().replace("\u00f8", "o").replace("\u0142", "l").replace("\u00df", "ss"))


def _record(work: dict) -> dict:
    """The fields of a Crossref record that a reference can be compared with."""
    first = (work.get("author") or work.get("editor") or [{}])[0]
    years = {str(d[0][0]) for k in ("published-print", "published-online", "published", "issued")
             if (d := (work.get(k) or {}).get("date-parts")) and d[0] and d[0][0]}
    return {"title": _plain((work.get("title") or [""])[0]), "author": _plain(first.get("family") or first.get("name")),
            "years": sorted(years), "journal": _plain((work.get("container-title") or [""])[0]), "doi": str(work.get("DOI", "")).lower()}


def _compare(text: str, r: dict) -> tuple[float, list[str]]:
    """How much of the registered title stands in the reference, and which other details differ."""
    text = re.sub(r"(https?://\S+|\b10\.\d{4,9}/\S+)", " ", text)
    have, title = set(words(text)), [w for w in words(r["title"]) if len(w) > 2]
    share = sum(w in have for w in title) / len(title) if title else 0.0
    problems = []
    if r["author"] and not set(words(r["author"])) <= have:
        problems.append(f"the first author is registered as {r['author']}")
    given = set(re.findall(r"(?<!\d)(?:19|20)\d\d(?!\d)", text))
    if r["years"] and given and not given & set(r["years"]):
        problems.append(f"the year is registered as {' or '.join(r['years'])}")
    return share, problems


def _named(r: dict) -> str:
    return ". ".join(x for x in [r["author"], "/".join(r["years"]), r["title"], r["journal"]] if x) + (f". doi:{r['doi']}" if r["doi"] else "")


def check_reference(item: dict, web: Web) -> dict | None:
    """Compare one reference with its registered record. Sets ``item['reference']``; returns the record that fits."""
    def result(status: str, problems: list[str] = (), r: dict | None = None) -> None:
        item["reference"] = {"status": status, "problems": list(problems), **({"registered": _named(r)} if r else {})}

    text, doi = item["text"], item.get("doi") or find_doi(item["text"])
    try:
        wrong = None
        if doi:
            work = (_json(web, "https://api.crossref.org/works/" + quote(doi, safe="")) or {}).get("message")
            if work:
                r = _record(work)
                share, problems = _compare(text, r)
                if share >= 0.5 or not r["title"]:
                    if r["title"] and share < 0.8:
                        problems.insert(0, "the title is registered differently")
                    result("details" if problems else "ok", problems, r)
                    return work
                if not problems:  # many journals print references without a title
                    result("ok", ["the title was not compared: the reference differs from it or has none"], r)
                    return work
                wrong = ("doi-wrong", r)
            elif _json(web, "https://doi.org/api/handles/" + quote(doi, safe="/")):
                result("elsewhere")  # registered with another agency, such as DataCite for arXiv and Zenodo
                return None
            else:
                wrong = ("doi-missing", None)
        found = _search(text, web)
        if found:
            work, r, problems = found
            item["doi_right"] = r["doi"]
            if wrong:
                result(wrong[0], [f"the reference fits doi:{r['doi']}"], wrong[1])
            else:
                result("details" if problems else "ok", problems, r)
            return work
        result(wrong[0] if wrong else "not-found", [], wrong[1] if wrong else None)
    except Unreachable as e:
        result("unchecked", [str(e)])
    return None


def _search(text: str, web: Web) -> tuple[dict, dict, list[str]] | None:
    query = urlencode({"query.bibliographic": re.sub(r"(https?://\S+|\bdoi:\s*\S+)", "", text)[:500], "rows": 5})
    answer = _json(web, "https://api.crossref.org/works?" + query) or {}
    fits = []
    for work in (answer.get("message") or {}).get("items") or []:
        r = _record(work)
        share, problems = _compare(text, r)
        long = len([w for w in words(r["title"]) if len(w) > 2]) >= 4
        if share >= 0.9 and (long or not problems):
            fits.append((len(problems), len(fits), work, r, problems))
    return min(fits)[2:] if fits else None


# --- the text of a cited paper --------------------------------------------------------------------

def _hits(doi: str, web: Web) -> list[dict]:
    """Records in Europe PMC that have exactly this DOI."""
    query = urlencode({"query": f'DOI:"{doi}"', "format": "json", "resultType": "core", "pageSize": 5})
    found = ((_json(web, f"{EPMC}/search?{query}") or {}).get("resultList") or {}).get("result") or []
    return [h for h in found if str(h.get("doi", "")).lower() == doi]


def _xml(hit: dict, web: Web) -> bytes | None:
    pmcid = str(hit.get("pmcid") or "")
    if not re.fullmatch(r"PMC\d+", pmcid) or hit.get("isOpenAccess") != "Y":
        return None
    try:
        if data := web.get(f"{EPMC}/{pmcid}/fullTextXML"):
            return data
    except Unreachable:
        pass  # Europe PMC fails on some articles for good; PubMed Central has the same ones
    return web.get(NCBI + pmcid[3:])


def fetch_paper(doi: str, web: Web) -> tuple[bytes, dict] | str:
    """The full text of an open-access paper as XML and its record, or the reason why there is none."""
    hits = _hits(doi, web)
    if not hits:
        return "not in Europe PMC"
    for hit in hits:
        if data := _xml(hit, web):
            text = jats(data, hit["pmcid"])
            if not text:
                return "the full text could not be read"
            if text.doi and text.doi != doi:
                return f"Europe PMC returned another paper ({text.doi})"
            return data, hit
    return "no open-access full text"


def find_text(doi: str, web: Web, work: dict | None = None) -> tuple[Draft, str] | None:
    """Full text from Europe PMC when it is open access, otherwise the abstract. Returns the text and what it is."""
    abstract = ""
    for hit in _hits(doi, web) if doi else []:
        abstract = abstract or _plain(hit.get("abstractText"))
        data = _xml(hit, web)
        if data and (text := jats(data, hit["pmcid"])):
            return text, "full text"
    abstract = abstract or _plain((work or {}).get("abstract"))
    if len(abstract) < 80:
        return None
    b = _Builder("abstract")
    b.heading("Abstract")
    b.add(abstract)
    return b.done(), "abstract"
