"""Source specs and content hashing.

Two normalisation modes. Prose (Markdown, text, HTML) collapses every whitespace run to one
space, so rewrapping or reformatting a document is not a change. Code and config formats where
indentation or line layout is significant (Python, YAML, JSON, ...) only normalise line endings
and trailing whitespace per line, so a whitespace-only edit is still a change.
"""
from __future__ import annotations

import hashlib
import html
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

MISSING = "MISSING"
MAX_URL_BYTES = 5_000_000   # only this much of a page is read and hashed
URL_SCHEMES = ("http", "https")
_WS = re.compile(r"\s+")
_TAGS = re.compile(r"<[^>]+>")
# Page furniture, left out of the text sketch so that it describes the article and not the site.
_FURNITURE = re.compile(r"<(head|script|style|nav|header|footer|aside|form|noscript|svg)\b", re.I)
SKETCH_BINS = 128
SKETCH_WORDS = 20_000
_sketches: dict[str, str | None] = {}  # address -> sketch of the text last fetched by hash_url
_last_page: dict[str, str] = {}  # only the latest page: anchors are compared right after the fetch
# Indentation/line layout carries meaning in these formats: normalise line endings and trailing
# whitespace only, instead of collapsing all whitespace.
_STRUCTURED_SUFFIXES = frozenset({
    ".py", ".pyi", ".yaml", ".yml", ".json", ".toml", ".ini", ".cfg", ".conf", ".sh", ".bash",
    ".zsh", ".js", ".jsx", ".ts", ".tsx", ".java", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs",
    ".go", ".rs", ".rb", ".php", ".sql", ".xml", ".html", ".htm", ".css", ".scss", ".tf",
    ".dockerfile", ".makefile", ".mk", ".gradle", ".properties", ".lock", ".csv", ".tsv",
})


@dataclass(frozen=True)
class SourceSpec:
    kind: str  # file | url | user | task
    ref: str
    origin: str | None = None  # where the content comes from, if not from ``ref`` itself
    quote: str | None = None   # the words in the source that a fact rests on
    symbol: str | None = None  # or the Python function, class or constant (see plumbline.anchors)

    @property
    def hashed(self) -> bool:
        return self.kind in ("file", "url")


def file(path: str, origin: str | None = None, quote: str | None = None, symbol: str | None = None) -> SourceSpec:
    """A file. ``quote`` or ``symbol`` narrows the fact to that part, so other edits do not make it stale."""
    if quote and symbol:
        raise ValueError("give a quote or a symbol, not both")
    if symbol and Path(path).suffix.lower() not in (".py", ".pyi"):
        raise ValueError("symbol anchors work for Python files only; use a quote")
    return SourceSpec("file", str(path), origin or None, quote or None, symbol or None)


def url(address: str, origin: str | None = None, quote: str | None = None) -> SourceSpec:
    """A web page. Only http(s) is accepted: urllib would also open file: and ftp: URLs.

    ``origin`` names where the content comes from when the page only repeats it: a DOI, the URL of the
    press release or paper, or a name. Keystone counts sources with one origin as one line.
    ``quote`` narrows the fact to those words, so other edits to the page do not make it stale.
    """
    scheme = urllib.parse.urlsplit(address).scheme.lower()
    if scheme not in URL_SCHEMES:
        raise ValueError(f"unsupported URL {address!r}: only http and https pages can be a source")
    return SourceSpec("url", address, origin or None, quote or None)


def user(statement: str) -> SourceSpec:
    return SourceSpec("user", statement)


def normalize(data: bytes | str) -> str:
    """Prose normalisation: every whitespace run collapses to one space."""
    text = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data
    return _WS.sub(" ", text).strip()


def normalize_lines(data: bytes | str) -> str:
    """Line-preserving normalisation for code and config: CRLF -> LF, trailing blanks stripped."""
    text = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def structured(ref: str) -> bool:
    """Whether ``ref`` names a file whose indentation and line layout are significant."""
    name = Path(ref).name.lower()
    if name in ("dockerfile", "makefile", "containerfile"):
        return True
    return Path(ref).suffix.lower() in _STRUCTURED_SUFFIXES


def digest(text: str, line_based: bool = False) -> str:
    normalized = normalize_lines(text) if line_based else normalize(text)
    return hashlib.sha256(normalized.encode()).hexdigest()


def hash_file(ref: str, root: Path) -> str:
    path = Path(ref)
    if not path.is_absolute():
        path = root / path
    try:
        return digest(path.read_bytes().decode("utf-8", errors="replace"), line_based=structured(ref))
    except (FileNotFoundError, IsADirectoryError, PermissionError):
        return MISSING


def hash_url(address: str, timeout: float = 10.0) -> str | None:
    """Hash of a page's text, or None when it cannot be fetched right now.

    None means "unknown", not "changed": a network blip must not make memory stale.
    """
    _last_page.clear()
    if urllib.parse.urlsplit(address).scheme.lower() not in URL_SCHEMES:
        return None
    try:
        req = urllib.request.Request(address, headers={"User-Agent": "plumbline"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(MAX_URL_BYTES).decode("utf-8", errors="replace")
    except Exception:
        return None
    _sketches[address] = text_sketch(html.unescape(_TAGS.sub(" ", _article(body))))
    text = html.unescape(_TAGS.sub(" ", body))
    _last_page[address] = text
    return digest(text)


def source_text(spec: SourceSpec, root: Path) -> str | None:
    """The text ``hash_source`` just hashed, or None if it cannot be read."""
    if spec.kind == "url":
        return _last_page.get(spec.ref)
    if spec.kind != "file":
        return None
    try:
        return (root / spec.ref).read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return None


def _article(body: str) -> str:
    """``body`` without page furniture. One forward pass: pages are untrusted, so no backtracking."""
    low, out, pos, unclosed = body.lower(), [], 0, set()
    if len(low) != len(body):  # a few characters change length in lower case
        body = low
    while m := _FURNITURE.search(body, pos):
        name = m.group(1).lower()
        end = -1 if name in unclosed else low.find(f"</{name}", m.end())
        if end < 0:
            unclosed.add(name)
            out.append(body[pos:m.end()])
            pos = m.end()
        else:
            out.append(body[pos:m.start()] + " ")
            pos = end
    return "".join(out) + body[pos:]


def text_sketch(text: str) -> str | None:
    """A small fingerprint that stays similar when most of the text is the same.

    One-permutation MinHash over five-word shingles: 128 bins of 4 hex digits. None for texts too
    short to compare.
    """
    words = re.findall(r"\w+", text.lower())[:SKETCH_WORDS]
    if len(words) < 40:
        return None
    low: list[int | None] = [None] * SKETCH_BINS
    for i in range(len(words) - 4):
        h = int.from_bytes(hashlib.blake2b(" ".join(words[i:i + 5]).encode(), digest_size=8).digest(), "big")
        b, h = h % SKETCH_BINS, h // SKETCH_BINS
        if low[b] is None or h < low[b]:
            low[b] = h
    return "".join("----" if h is None else f"{h & 0xFFFF:04x}" for h in low)


def source_sketch(spec: SourceSpec) -> str | None:
    """The sketch of a page, from the fetch that hashed it. Files are compared by hash only."""
    return _sketches.get(spec.ref) if spec.kind == "url" else None


def hash_source(spec: SourceSpec, root: Path) -> str | None:
    if spec.kind == "file":
        return hash_file(spec.ref, root)
    if spec.kind == "url":
        return hash_url(spec.ref)
    return None
