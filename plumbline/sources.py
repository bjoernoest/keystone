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

    @property
    def hashed(self) -> bool:
        return self.kind in ("file", "url")


def file(path: str) -> SourceSpec:
    return SourceSpec("file", str(path))


def url(address: str) -> SourceSpec:
    """A web page. Only http(s) is accepted: urllib would also open file: and ftp: URLs."""
    scheme = urllib.parse.urlsplit(address).scheme.lower()
    if scheme not in URL_SCHEMES:
        raise ValueError(f"unsupported URL {address!r}: only http and https pages can be a source")
    return SourceSpec("url", address)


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
    if urllib.parse.urlsplit(address).scheme.lower() not in URL_SCHEMES:
        return None
    try:
        req = urllib.request.Request(address, headers={"User-Agent": "plumbline"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(MAX_URL_BYTES).decode("utf-8", errors="replace")
    except Exception:
        return None
    return digest(html.unescape(_TAGS.sub(" ", body)))


def hash_source(spec: SourceSpec, root: Path) -> str | None:
    if spec.kind == "file":
        return hash_file(spec.ref, root)
    if spec.kind == "url":
        return hash_url(spec.ref)
    return None
