"""Text helpers: exact quotes, sentences, numbers, citations and figure labels. No model involved."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal

# One character for one character, so that a position in folded text is a position in the original.
_FOLD = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2010": "-", "\u2011": "-",
                       "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2212": "-"})


def clean(text: str) -> str:
    text = re.sub("[\u00ad\u200b\u2060\ufeff]", "", unicodedata.normalize("NFC", text))
    return re.sub(r"\s+", " ", text).strip()


def short(text: str, length: int = 90) -> str:
    """Cut at a word, for lists."""
    return text if len(text) <= length else text[:length].rsplit(" ", 1)[0].rstrip(" .,;:(") + "\u2026"


def find_quote(quote: str, text: str) -> tuple[int, int] | None:
    """Where ``quote`` stands in ``text``, word for word. Only spacing, quote marks and dashes may differ.

    A match may not stop inside a word or a number: "rose by 1" is not in "rose by 14" or "rose by 1.4".
    """
    quote = clean(quote).translate(_FOLD)
    if not quote:
        return None
    before = r"(?<!\w)(?<!\d[.,])" if quote[0].isdigit() else r"(?<!\w)" if re.match(r"\w", quote) else ""
    after = r"(?!\w)(?![.,]\d)" if quote[-1].isdigit() else r"(?!\w)" if re.search(r"\w$", quote) else ""
    found = re.search(before + re.escape(quote) + after, text.translate(_FOLD))
    return found.span() if found else None


_ABBREVIATION = re.compile(r"(?:\b(?:al|[Ff]igs?|[Tt]ab|[Rr]efs?|[Ee]qs?|vs|cf|ca|approx|[Nn]o|spp?|var|subsp|[A-Z])|e\.g|i\.e)\.$")


def sentences(text: str) -> list[tuple[int, int]]:
    """Start and end of each sentence. A citation mark directly after the full stop belongs to it."""
    out, start = [], 0
    for m in re.finditer(r"[.!?][\"')\u201d]?(?:\s?\[[\d,;\s\u2013-]+\])?(?=\s+[\"'(\[\u201c]?[A-Z0-9]|\s*$)", text):
        if _ABBREVIATION.search(text[start:m.start() + 1]) and m.end() < len(text.rstrip()):
            continue
        out.append((start, m.end()))
        start = m.end() + len(text[m.end():]) - len(text[m.end():].lstrip())
    if start < len(text):
        out.append((start, len(text)))
    return out


def sentence_span(text: str, start: int, end: int) -> tuple[int, int]:
    """The whole sentence or sentences that ``start:end`` touches."""
    hit = [(a, b) for a, b in sentences(text) if a < end and b > start]
    return (hit[0][0], hit[-1][1]) if hit else (start, end)


# --- figures and tables ---------------------------------------------------------------------------

_LABEL = re.compile(r"\b(Supplementary |Supp\. |Extended Data )?(Fig(?:ure)?s?\.?|Tab(?:le)?s?\.?)\s?"
                    r"(S?\d+)((?:\s?[a-z]\b)?(?:\s?(?:,|and|&|-|\u2013)\s?S?\d+[a-z]?\b)*)")


def labels(text: str) -> list[str]:
    """Figures and tables named in ``text``, as "Figure 2" or "Table S1"."""
    out: list[str] = []
    for m in _LABEL.finditer(text):
        kind = "Figure" if m[2].startswith("F") else "Table"
        numbers = [m[3]]
        for sep, n in re.findall(r"(,|and|&|-|\u2013)\s?(S?\d+)", m[4] or ""):
            if sep in "-\u2013" and n.isdigit() and numbers[-1].isdigit() and 0 < int(n) - int(numbers[-1]) < 30:
                numbers += [str(i) for i in range(int(numbers[-1]) + 1, int(n) + 1)]
            else:
                numbers.append(n)
        prefix = (m[1] or "").replace("Supp.", "Supplementary")
        out += [f"{prefix}{kind} {n}" for n in numbers]
    return list(dict.fromkeys(out))


# --- references and citations ---------------------------------------------------------------------

@dataclass
class Ref:
    id: str
    text: str
    number: int | None = None
    surname: str = ""
    year: str = ""
    doi: str = ""
    title: str = ""


_DOI = re.compile(r"\b10\.\d{4,9}/[^\s\"<>{}]+")
_PARTICLE = r"(?:(?:van|von|de|der|den|del|della|di|da|la|le|ten|ter|Van|Von|De|Der|Di|Da|La|Le)\s)*"
_NAME = _PARTICLE + r"[A-Z\u00c0-\u00de][\w\u2019'-]+"
_YEAR = r"(?:19|20)\d\d[a-z]?"


def find_doi(text: str) -> str:
    m = _DOI.search(text)
    return m[0].rstrip(".,;)]").lower() if m else ""


def plain_ref(text: str, index: int) -> Ref:
    """A reference from a typed list, such as "[3] Smith J, Lee K. Title. Journal (2020)"."""
    text = clean(text)
    m = re.match(r"(?:\[(\d+)\]|(\d{1,3})[.)])\s*", text)
    number = int(m[1] or m[2]) if m else None
    body = text[m.end():] if m else re.sub(r"^[-*\u2022]\s+", "", text)
    name = re.match(_NAME, body)
    year = re.search(rf"\(({_YEAR})\)", body) or re.search(rf"\b({_YEAR})\b", body)
    return Ref(f"ref{number or index}", body, number or index, name[0] if name else "", year[1] if year else "",
               find_doi(body))


@dataclass
class Citation:
    start: int
    end: int
    raw: str
    refs: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)


def citations(text: str, refs: dict[str, Ref]) -> list[Citation]:
    """Citation marks in ``text`` and the references they point to. Understands [1, 3-5], [@key] and (Name, 2020)."""
    by_number = {r.number: r.id for r in refs.values() if r.number}
    by_name: dict[tuple[str, str], list[str]] = {}
    for r in refs.values():
        by_name.setdefault((r.surname.lower(), r.year), []).append(r.id)
    out: list[Citation] = []

    def named(name: str, year: str, certain: bool, c: Citation) -> None:
        hits = by_name.get((name.replace("\u2019", "'").lower(), year), [])
        if len(hits) == 1:
            c.refs += hits
        elif hits or certain:
            c.missing.append(f"{name} {year}" + (" (several references fit)" if hits else ""))

    for m in re.finditer(r"\[(\d{1,3}(?:\s?[,;\u2013-]\s?\d{1,3})*)\]", text):
        if re.search(r"(?:CI|[Ii]nterval|[Rr]ange)s?[:,=]?\s*$", text[:m.start()]):
            continue  # "95% CI [12, 18]" is an interval
        c = Citation(*m.span(), m[0])
        for part in re.split(r"[,;]", m[1]):
            ends = [int(n) for n in re.findall(r"\d+", part)]
            for n in range(ends[0], ends[-1] + 1) if ends[0] <= ends[-1] < ends[0] + 100 else ends:
                (c.refs if n in by_number else c.missing).append(by_number.get(n, str(n)))
        out.append(c)
    for m in re.finditer(r"\[[^\[\]]*@[^\[\]]*\]|(?<![\w.\[@])@[A-Za-z][\w:.#$%&+?<>~/-]*\w", text):
        c = Citation(*m.span(), m[0])
        for key in re.findall(r"@\{?([\w][\w:.#$%&+?<>~/-]*\w|\w)", m[0]):
            (c.refs if key in refs else c.missing).append(key)
        out.append(c)
    for m in re.finditer(r"\(([^()]*?(?:19|20)\d\d[^()]*)\)", text):
        c = Citation(*m.span(), m[0])
        for part in m[1].split(";"):
            p = re.search(rf"({_NAME})((?: et al\.?)?(?:,? (?:and|&) {_NAME})?),? ({_YEAR}(?:, ?(?:{_YEAR}|[a-z]\b))*)", part)
            if p:
                years = re.findall(_YEAR, p[3])
                years += [years[0][:4] + s for s in re.findall(r", ?([a-z])\b", p[3])]
                for y in years:
                    named(p[1], y, bool(p[2]), c)
        if c.refs or c.missing:
            out.append(c)
    for m in re.finditer(rf"({_NAME})((?: et al\.?)|(?: (?:and|&) {_NAME}))? \(({_YEAR})\)", text):
        c = Citation(*m.span(), m[0])
        named(m[1], m[3], bool(m[2]), c)
        if c.refs or c.missing:
            out.append(c)
    for c in out:
        c.refs, c.missing = list(dict.fromkeys(c.refs)), list(dict.fromkeys(c.missing))
    return sorted(out, key=lambda c: c.start)


# --- numbers --------------------------------------------------------------------------------------

_WORDS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                     "fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}


@dataclass(frozen=True)
class Number:
    value: Decimal
    decimals: int
    percent: bool
    raw: str
    start: int

    def agrees(self, other: "Number") -> bool:
        """Same number, or ``other`` rounds to this one. 0.18 and 18% are the same number."""
        if self.percent and not other.percent and other.value <= 1 and other.decimals:
            return round(other.value * 100, self.decimals) == self.value
        if other.percent and not self.percent and self.value <= 1 and self.decimals:
            return round(other.value / 100, self.decimals) == self.value
        if other.decimals < self.decimals:
            return other.value == self.value
        half = Decimal(5).scaleb(-self.decimals - 1)
        return abs(other.value - self.value) <= half


def numbers(text: str, skip: list[Citation] = ()) -> list[Number]:
    """Measured numbers. Citation marks, figure numbers, years and digits inside names (B73) are left out."""
    chars = list(text)
    for a, b in [(c.start, c.end) for c in skip] + [m.span() for m in _LABEL.finditer(text)]:
        chars[a:b] = " " * (b - a)
    text = "".join(chars)
    out = []
    for m in re.finditer(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(\s?%| per ?cent\b)?", text):
        whole, part, pct = m[1].replace(",", ""), m[2] or "", bool(m[3])
        if re.fullmatch(r"(19|20)\d\d", m[1]) and not part and not pct:
            continue
        out.append(Number(Decimal(whole + part), max(0, len(part) - 1), pct, m[0].strip(), m.start()))
    for m in re.finditer(r"\b(" + "|".join(_WORDS) + r")\b(\s?%| per ?cent\b)?", text, re.I):
        out.append(Number(Decimal(_WORDS[m[1].lower()]), 0, bool(m[2]), m[0], m.start()))
    return sorted(out, key=lambda n: n.start)
