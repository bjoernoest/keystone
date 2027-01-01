"""Decide which sources really come from one place.

A hostname is a poor stand-in for an origin: five news sites can carry one press release, and one
preprint server hosts thousands of unrelated papers. Sources are grouped when they share

1. a declared origin (``url(address, origin=...)``: a DOI, a URL or a name),
2. an identifier in the address (DOI, arXiv id, PubMed id, repository owner, ...),
3. a publisher (registrable domain), when there is no better identifier, or
4. their content: the same hash, or a largely overlapping text sketch.

Pages on hosts anyone can post to (forums, video sites, shared documents) say nothing about who is
behind them. Unless one of the other signals applies, they are pooled in a single ``unknown`` origin,
so together they never count as more than one independent line.

Grouping is a heuristic. Two texts that report one event in different words are not linked; declare
their origin.
"""
from __future__ import annotations

import hashlib
import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import parse_qs, unquote, urlsplit

UNKNOWN = "unknown"
SAME_TEXT = 0.25  # estimated Jaccard similarity of word shingles; unrelated pages score close to 0
_EMPTY_HASH = hashlib.sha256(b"").hexdigest()
_BIN = 4          # hex digits per sketch bin, see plumbline.sources.text_sketch
_EMPTY_BIN = "-" * _BIN

_DOI = re.compile(r"10\.\d{4,9}/[^\s?#&\"<>]+", re.I)
_DOI_TAIL = re.compile(r"(?:/(?:full|abstract|pdf|epub|html|meta|summary)|\.(?:pdf|full|abstract|full-text))+$", re.I)
_PREPRINT_VERSION = re.compile(r"^(10\.(?:1101|64898)/.+?)v\d+$")
_ARXIV = re.compile(r"(?:abs|pdf|html|papers)/((?:[a-z-]+(?:\.[a-z]{2})?/\d{7})|(?:\d{4}\.\d{4,5}))(?:v\d+)?", re.I)
_ARXIV_DOI = re.compile(r"^10\.48550/arxiv\.(.+?)(?:v\d+)?$")

# Second-level names under which organisations register (example.co.uk, example.com.au).
_SECOND_LEVEL = {"ac", "co", "com", "edu", "gov", "gob", "gouv", "ne", "net", "nom", "or", "org"}
# Each subdomain belongs to someone else.
_HOSTED = {"github.io", "gitlab.io", "readthedocs.io", "gitbook.io", "substack.com", "blogspot.com", "wordpress.com",
           "medium.com", "tumblr.com", "netlify.app", "vercel.app", "pages.dev", "web.app", "herokuapp.com"}
# The first path segment is the owner.
_OWNED = {"github.com": "github", "raw.githubusercontent.com": "github", "gist.github.com": "github",
          "gitlab.com": "gitlab", "bitbucket.org": "bitbucket", "huggingface.co": "huggingface"}
# Anyone can post here, and the address does not say who did.
_OPEN = {"reddit.com", "youtube.com", "youtu.be", "medium.com", "facebook.com", "linkedin.com", "x.com",
         "twitter.com", "stackoverflow.com", "stackexchange.com", "quora.com", "researchgate.net", "academia.edu",
         "semanticscholar.org", "scribd.com", "slideshare.net", "docs.google.com", "drive.google.com",
         "news.ycombinator.com", "pastebin.com", "archive.org", "arxiv.org", "biorxiv.org", "medrxiv.org",
         "doi.org", "ssrn.com", "zenodo.org", "figshare.com", "github.com", "gitlab.com", "huggingface.co",
         "substack.com", "wordpress.com", "bit.ly", "t.co", "tinyurl.com"}


@dataclass(frozen=True)
class Origin:
    id: str
    label: str
    basis: str  # declared | identifier | publisher | content | unknown


def registrable(host: str) -> str:
    """``docs.example.co.uk`` -> ``example.co.uk``. A heuristic, not the full public suffix list."""
    host = host.lower().rstrip(".")
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    parts = host.split(".")
    if len(parts) <= 2:
        return host
    if ".".join(parts[-2:]) in _HOSTED and parts[-3] != "www":
        return ".".join(parts[-3:])
    if len(parts[-1]) == 2 and parts[-2] in _SECOND_LEVEL:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def doi_key(text: str) -> str | None:
    m = _DOI.search(unquote(text))
    if not m:
        return None
    doi = _DOI_TAIL.sub("", m.group(0).rstrip(".,;)/")).lower()
    if a := _ARXIV_DOI.match(doi):
        return f"arxiv:{a.group(1)}"
    if v := _PREPRINT_VERSION.match(doi):
        doi = v.group(1)
    return f"doi:{doi}"


def url_key(address: str) -> tuple[str | None, str]:
    """``(key, basis)`` for an address; the key is None when the address does not reveal an origin."""
    if m := re.match(r"https?://web\.archive\.org/web/[^/]+/(https?:/.+)", address, re.I):
        address = re.sub(r"^(https?:)/+", r"\1//", m.group(1), flags=re.I)
    try:
        parts = urlsplit(address)
        host = (parts.hostname or "").lower().removeprefix("www.")
    except ValueError:
        return None, UNKNOWN
    if not host:
        return None, UNKNOWN
    path = [p for p in unquote(parts.path).split("/") if p]
    site = registrable(host)
    if site == "arxiv.org" or (host == "huggingface.co" and path[:1] == ["papers"]):
        if m := _ARXIV.search("/".join(path)):
            return f"arxiv:{m.group(1).lower()}", "identifier"
    if key := doi_key(f"{parts.path}?{parts.query}"):
        return key, "identifier"
    if site == "nature.com" and path[:1] == ["articles"] and len(path) > 1:
        return f"doi:10.1038/{path[1].lower().removesuffix('.pdf')}", "identifier"
    if host == "pubmed.ncbi.nlm.nih.gov" and path:
        return f"pmid:{path[0]}", "identifier"
    if m := re.search(r"\bPMC\d+\b", parts.path, re.I):
        return f"pmc:{m.group(0).lower()}", "identifier"
    if site == "sciencedirect.com" and "pii" in path[:-1]:
        return f"pii:{path[path.index('pii') + 1].lower()}", "identifier"
    if host in _OWNED and path:
        return f"{_OWNED[host]}:{path[0].lower()}", "identifier"
    if host == "medium.com" and path and path[0].startswith("@"):
        return f"medium:{path[0].lower()}", "identifier"
    if host == "openreview.net" and (forum := parse_qs(parts.query).get("id")):
        return f"openreview:{forum[0]}", "identifier"
    if host in _OPEN or site in _OPEN:
        return None, UNKNOWN
    return f"site:{site}", "publisher"


def declared_key(origin: str) -> str:
    """The key of an origin someone wrote down: an identifier when it holds one, else the name itself."""
    origin = " ".join(origin.split())
    if m := re.fullmatch(r"arxiv:\s*(.+?)(?:v\d+)?", origin, re.I):
        return f"arxiv:{m.group(1).lower()}"
    if re.match(r"https?://", origin, re.I):
        return url_key(origin)[0] or f"ref:{origin.lower().rstrip('/')}"
    return doi_key(origin) or f"name:{origin.lower()}"


def _bins(sketch: object) -> list[str]:
    s = sketch if isinstance(sketch, str) else ""
    return [s[i:i + _BIN] for i in range(0, len(s), _BIN)]


def assign_origins(sources: dict[str, dict]) -> dict[str, Origin]:
    """Origin per source id. Files and statements with no known relative are left out: each is its own root."""
    parent = {sid: sid for sid in sources}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    keys: dict[str, tuple[str, str]] = {}
    first: dict[tuple, str] = {}

    def join(sid: str, token: tuple) -> None:
        parent[find(sid)] = find(first.setdefault(token, sid))

    for sid, s in sources.items():
        kind, ref = s.get("kind"), str(s.get("ref", ""))
        if s.get("origin"):
            keys[sid] = (declared_key(str(s["origin"])), "declared")
        elif kind == "url":
            key, basis = url_key(ref)
            if key:
                keys[sid] = (key, basis)
        if kind == "url":
            join(sid, ("ref", ref.split("#")[0].rstrip("/")))
        if sid in keys:
            join(sid, ("key", keys[sid][0]))
        h = s.get("hash")
        if kind in ("file", "url") and h and h not in (_EMPTY_HASH, "MISSING"):
            join(sid, ("hash", h))

    # Near-duplicate text: count matching sketch bins through an index instead of comparing all pairs.
    index: dict[tuple[int, str], list[str]] = {}
    filled = {sid: b for sid, s in sources.items() if (b := _bins(s.get("sketch")))}
    for sid, bins in filled.items():
        shared: dict[str, int] = {}
        for i, value in enumerate(bins):
            if value == _EMPTY_BIN:
                continue
            peers = index.setdefault((i, value), [])
            for other in peers:
                shared[other] = shared.get(other, 0) + 1
            peers.append(sid)
        for other, same in shared.items():
            theirs = filled[other]
            used = sum(1 for a, b in zip(bins, theirs) if a != _EMPTY_BIN or b != _EMPTY_BIN)
            if len(bins) == len(theirs) and same / used >= SAME_TEXT:
                parent[find(sid)] = find(other)

    groups: dict[str, list[str]] = {}
    for sid in sources:
        groups.setdefault(find(sid), []).append(sid)
    rank = {"declared": 0, "identifier": 1, "publisher": 2}
    out: dict[str, Origin] = {}
    for members in groups.values():
        named = sorted({keys[m] for m in members if m in keys}, key=lambda k: (rank[k[1]], k[0]))
        if named:
            key, basis = named[0]
            label = key.split(":", 1)[1] if key.startswith(("site:", "name:", "ref:")) else key
            if len({k for k, _ in named}) > 1:
                basis = "content"
            origin = Origin(f"origin:{label}", label, basis)
        elif all(sources[m].get("kind") == "url" for m in members):
            origin = Origin(f"origin:{UNKNOWN}", UNKNOWN, UNKNOWN)
        elif len(members) > 1:
            label = str(sources[min(members)].get("ref"))
            origin = Origin(f"origin:{label}", label, "content")
        else:
            continue
        out.update(dict.fromkeys(members, origin))
    return out
