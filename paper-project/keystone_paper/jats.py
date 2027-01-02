"""Articles in the XML format of PubMed Central and Europe PMC (JATS): text, references and the citations the publisher marked."""
from __future__ import annotations

import re
from xml.etree import ElementTree

from .read import Draft, _Builder
from .text import Citation, Ref, clean, find_doi

# Private characters that mark a citation while the text is put together. They are gone from the finished text.
_OPEN, _MID, _CLOSE = "\ue000", "\ue001", "\ue002"
_MARK = re.compile(f"{_OPEN}([^{_MID}]*){_MID}([^{_CLOSE}]*){_CLOSE}")


def _all(e: ElementTree.Element | None) -> str:
    return clean("".join(e.itertext())) if e is not None else ""


def _text(e: ElementTree.Element | None) -> str:
    """The text of an element, with every citation the publisher linked to a reference put between marks."""
    if e is None:
        return ""
    out: list[str] = []

    def walk(x: ElementTree.Element) -> None:
        cites = x.tag == "xref" and x.get("ref-type") == "bibr"
        raised = x.tag == "sup" and x.find(".//xref[@ref-type='bibr']") is not None
        if cites:
            out.append(f"{_OPEN}{x.get('rid', '')}{_MID}{''.join(x.itertext())}{_CLOSE}")
        elif x.tag not in ("fn", "table-wrap", "fig", "disp-formula", "tex-math", "annotation"):
            out.append("[" if raised else "")  # a raised 3 after a word becomes [3], so that it is not read as part of it
            out.append(x.text or "")
            for c in x:
                walk(c)
                out.append(c.tail or "")
            out.append("]" if raised else "")
    walk(e)
    return clean("".join(out))


def _unmark(text: str, refs: dict[str, Ref]) -> tuple[str, list[Citation]]:
    order = list(refs)
    parts, cites, at, last = [], [], 0, 0
    for m in _MARK.finditer(text):
        between = text[last:m.start()]
        parts.append(between)
        at += len(between)
        ids = m[1].split()
        c = Citation(at, at + len(m[2]), m[2], [i for i in ids if i in refs], [i for i in ids if i not in refs])
        before = cites[-1] if cites else None
        if before and before.refs and c.refs and re.fullmatch(r"\s*[-\u2010-\u2014]\s*", between):  # [3-6] marks only 3 and 6
            a, b = order.index(before.refs[-1]), order.index(c.refs[0])
            if 0 < b - a < 60:
                c.refs = order[a + 1:b] + c.refs
        cites.append(c)
        parts.append(m[2])
        at += len(m[2])
        last = m.end()
    parts.append(text[last:])
    return "".join(parts), cites


def _references(root: ElementTree.Element) -> dict[str, Ref]:
    refs: dict[str, Ref] = {}
    for n, r in enumerate(root.iterfind(".//ref-list//ref"), 1):
        c = next((x for x in r.iter() if x.tag in ("element-citation", "mixed-citation", "nlm-citation", "citation")), None)
        if c is None or not r.get("id"):
            continue
        doi = next((find_doi(_all(x)) for x in c.iter("pub-id") if x.get("pub-id-type") == "doi"), "") or find_doi(" ".join(
            [_all(c), *(v for x in c.iter("ext-link") for k, v in x.attrib.items() if k.endswith("href"))]))
        names = [" ".join(_all(x.find(t)) for t in ("surname", "given-names") if x.find(t) is not None) for x in c.iter() if x.tag in ("name", "string-name")]
        first = c.find(".//surname") if c.find(".//surname") is not None else c.find(".//collab")
        title = _all(c.find(".//article-title")) or _all(c.find(".//chapter-title"))
        year = (re.search(r"(?:19|20)\d\d[a-z]?", _all(c.find(".//year"))) or [""])[0]
        if title and names:  # the publisher's fields; printed references often lack spaces between them
            text = ". ".join(x for x in [", ".join(names[:6]) + (" et al" if len(names) > 6 else ""), f"({year})" if year else "", title.rstrip("."),
                                         _all(c.find(".//source"))] if x)
        else:
            text = _all(c)
        refs[r.get("id", "")] = Ref(r.get("id", ""), text or f"reference {n}", None, _all(first), year, doi, title)
    return refs


def jats(data: bytes, name: str) -> Draft | None:
    """None when this is not an article with a body."""
    if b"<!ENTITY" in data:
        return None
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError:
        return None
    body = root.find(".//body")
    if body is None:
        return None
    b = _Builder(name)
    meta = root.find(".//article-meta")
    b.draft.title = _all(meta.find("title-group/article-title")) if meta is not None else ""
    b.draft.doi = next((_all(x).lower() for x in (meta if meta is not None else []) if x.tag == "article-id" and x.get("pub-id-type") == "doi"), "")

    if meta is not None:
        people = [_all(n) for n in meta.iterfind("contrib-group/contrib[@contrib-type='author']/name/surname")]
        years = [_all(y) for y in meta.iterfind("pub-date/year")]
        b.draft.reference = ". ".join(x for x in [
            ", ".join(people[:3]) + (" et al" if len(people) > 3 else ""), f"({min(years)})" if years else "", b.draft.title.rstrip("."),
            _all(root.find(".//journal-title"))] if x)

    def walk(e: ElementTree.Element, depth: int) -> None:
        for c in e:
            if c.tag == "sec":
                if c.find("title") is not None:
                    b.heading(_all(c.find("title")), depth)
                walk(c, depth + 1)
            elif c.tag in ("fig", "table-wrap"):
                b.add(f"{_all(c.find('label')).rstrip('.')}. {_text(c.find('caption'))}", "caption")
                rows = [" | ".join(_text(x) for x in r if x.tag in ("td", "th")) for r in c.iter("tr")]
                b.add(" ; ".join(rows), "table")
            elif c.tag == "p":
                b.add(_text(c))
                walk(c, depth) if c.find(".//fig") is not None or c.find(".//table-wrap") is not None else None
            elif c.tag not in ("title", "label", "ref-list", "disp-formula", "supplementary-material"):
                walk(c, depth)

    front = root.find(".//front")
    for a in (front.iter("abstract") if front is not None else ()):
        if a.get("abstract-type") in (None, "summary"):
            b.heading("Abstract")
            for p in a.iter("p"):
                b.add(_text(p))
    b.role, b.title, b.depth = "other", "", 99
    walk(body, 1)
    for s in root.iterfind(".//back//*"):  # accession numbers often stand only here
        if s.tag in ("sec", "notes") and re.search("data", " ".join([s.get("sec-type", ""), s.get("notes-type", ""), _all(s.find("title"))]), re.I):
            b.heading("Data availability")
            for p in s.iter("p"):
                b.add(_text(p))
    if not b.draft.passages:
        return None
    d = b.done(_references(root))
    for p in d.passages:
        p.text, marked = _unmark(p.text, d.refs)
        d._cites[p.id] = marked
    return d
