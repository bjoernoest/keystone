"""Anchors: the part of a source a fact rests on.

Without one, any edit to a file makes every fact from it stale. With one, only an edit to the quoted
words or to the named Python symbol does.

* A **quote** holds while its words are still in the text. Whitespace, line endings and Unicode
  composition are normalised, and nothing else: one changed word can flip the meaning, so matching is
  never fuzzy. Text around the quote is not watched; quote enough to carry the meaning.
* A **symbol** (``refresh``, ``Session.ttl``, ``MAX_AGE``) holds while its syntax tree is the same, so
  formatting, comments and docstrings do not matter. Code that it calls is not watched.
"""
from __future__ import annotations

import ast
import difflib
import re
import unicodedata
from typing import Any

KINDS = ("quote", "symbol")
_NEAREST_WORDS = 20_000


class AnchorError(ValueError):
    """The anchor cannot be found in the source it is supposed to come from."""


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", text)).strip()


def holds_quote(quote: str, text: str) -> bool:
    """Whether the words of ``quote`` are in ``text``, both already cleaned.

    A match must not continue a word or number: "costs 10" is not in "costs 100" or "costs 10.5".
    """
    before = r"(?<!\w)(?<!\d[.,])" if quote[:1].isdigit() else r"(?<!\w)" if re.match(r"\w", quote) else ""
    after = r"(?!\w)(?![.,]\d)" if quote[-1:].isdigit() else r"(?!\w)" if re.search(r"\w$", quote) else ""
    return re.search(before + re.escape(quote) + after, text) is not None


def _definitions(body: list[ast.stmt], name: str) -> list[ast.stmt]:
    """Statements in ``body`` that define ``name``, also inside if/try/with blocks."""
    out: list[ast.stmt] = []
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name == name:
                out.append(node)
            continue
        targets = node.targets if isinstance(node, ast.Assign) else \
            [node.target] if isinstance(node, (ast.AnnAssign, ast.AugAssign)) else []
        if any(isinstance(t, ast.Name) and t.id == name for target in targets for t in ast.walk(target)):
            out.append(node)
        for field in ("body", "orelse", "finalbody"):
            out += _definitions(getattr(node, field, None) or [], name)
        for handler in getattr(node, "handlers", []):
            out += _definitions(handler.body, name)
    return out


def _without_docstrings(node: ast.AST) -> None:
    for n in ast.walk(node):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and \
                n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant) and \
                isinstance(n.body[0].value.value, str):
            n.body = n.body[1:] or [ast.Pass()]


def symbol_code(name: str, text: str) -> str | None:
    """Canonical code of a dotted name in Python source, or None if it is missing or does not parse."""
    try:
        found: list[Any] = [ast.parse(text)]
        for part in name.split("."):
            found = [d for scope in found if hasattr(scope, "body") for d in _definitions(scope.body, part)]
        for d in found:
            _without_docstrings(d)
        return "\n".join(ast.unparse(d) for d in found) or None
    except (SyntaxError, ValueError, RecursionError):
        return None


def _same_code(a: str, b: str) -> bool:
    """Compare syntax trees, so a Python upgrade that prints code differently is not a change."""
    try:
        return a == b or ast.dump(ast.parse(a)) == ast.dump(ast.parse(b))
    except (SyntaxError, ValueError, RecursionError):
        return False


def nearest(quote: str, text: str) -> str | None:
    """The passage that most resembles a quote that is gone. Shown to whoever re-checks, never matched."""
    q, words = quote.split(), text.split()[:_NEAREST_WORDS]
    m = difflib.SequenceMatcher(None, q, words, autojunk=False).find_longest_match()
    if m.size < 3 and 2 * m.size < len(q):
        return None
    start = max(m.b - m.a, 0)
    return " ".join(words[start:start + len(q) + 3])


def create(kind: str, value: str, text: str | None) -> dict:
    """A stored anchor: what to look for and what it said. ``text`` is None if the source is unreadable now."""
    value = clean(value) if kind == "quote" else value.strip()
    if not value:
        raise AnchorError(f"an empty {kind} is not an anchor")
    if kind == "quote":
        if text is not None and not holds_quote(value, clean(text)):
            raise AnchorError(f"the source does not contain this quote: {value[:120]!r}. Quote it exactly.")
        return {"kind": kind, "value": value, "content": value}
    code = symbol_code(value, text) if text is not None else None
    if code is None:
        raise AnchorError(f"no Python symbol {value!r} in the source (or the file does not parse)")
    return {"kind": kind, "value": value, "content": code}


def compare(anchor: dict, text: str | None) -> tuple[bool, str | None]:
    """``(still holds, what the source says now)``. An anchor without content no longer narrows anything."""
    if anchor["content"] is None or text is None:
        return False, None
    if anchor["kind"] == "quote":
        now = clean(text)
        return (True, anchor["content"]) if holds_quote(anchor["content"], now) else \
            (False, nearest(anchor["content"], now))
    code = symbol_code(anchor["value"], text)
    return code is not None and _same_code(anchor["content"], code), code


def rebase(anchor: dict, text: str | None) -> dict:
    """The anchor after someone confirmed the fact against the current source.

    A changed symbol is watched in its new form. A quote that is gone cannot be: the fact then rests on
    the whole source, until it is remembered again with a new quote.
    """
    ok, now = compare(anchor, text)
    if ok:
        return anchor
    return {**anchor, "content": now if anchor["kind"] == "symbol" else None}
