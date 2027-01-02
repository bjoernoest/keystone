"""Read a draft (Word, LaTeX, Markdown or plain text) into passages, references and figure labels."""
from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree

from .text import Citation, Ref, citations, clean, find_doi, find_quote, labels, plain_ref

MAX_XML = 200_000_000


class DraftError(ValueError):
    """The draft cannot be read."""


@dataclass
class Passage:
    id: str
    role: str  # abstract, introduction, methods, results, discussion, conclusion, other
    section: str
    text: str
    kind: str = "text"  # text, caption or table


@dataclass
class Draft:
    name: str
    passages: list[Passage] = field(default_factory=list)
    refs: dict[str, Ref] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    sha256: str = ""
    title: str = ""
    doi: str = ""
    reference: str = ""  # how to cite this paper, when the file says so

    def __post_init__(self) -> None:
        self._cites: dict[str, list[Citation]] = {}

    def cites(self, p: Passage) -> list[Citation]:
        if p.id not in self._cites:
            self._cites[p.id] = citations(p.text, self.refs)
        return self._cites[p.id]

    def locate(self, quote: str) -> tuple[Passage, int, int] | None:
        for p in self.passages:
            if span := find_quote(quote, p.text):
                return p, *span
        return None

    @property
    def labels(self) -> list[str]:
        return list(dict.fromkeys(x for p in self.passages for x in labels(p.text)))


_ROLES = (("references", r"references?( cited)?|bibliography|literature cited|works cited"),
          ("abstract", r"(graphical |structured )?abstract|summary"),
          ("introduction", r"introduction|background"),
          ("methods", r"(materials?|patients?|methods?|experimental|online methods|data)\b.*|statistical analys[ie]s"),
          ("discussion", r"(general )?discussion.*"),
          ("results", r"results?\b.*|findings"),
          ("conclusion", r"(concluding|conclusions?)\b.*|outlook"),
          ("skip", r"(acknowledge?ments?|funding|author contributions?|(declaration of )?(competing|conflicts? of) "
                   r"interests?|ethics( statement)?|keywords)\b.*"))


def role_of(title: str) -> str | None:
    t = re.sub(r"^(?:\d+(?:\.\d+)*[.)]?|[IVX]+[.)])\s*", "", clean(title)).strip(" :.").lower()
    if re.match(r"results? (and|&) discussion", t):
        return "results"
    return next((role for role, rx in _ROLES if re.fullmatch(rx, t)), None)


class _Builder:
    """Collects headings and paragraphs; a subsection keeps the role of its section."""

    def __init__(self, name: str):
        self.draft = Draft(name)
        self.role, self.title, self.depth, self.ref_lines = "other", "", 99, []

    def heading(self, title: str, depth: int = 1) -> None:
        role = role_of(title)
        if not role and not self.draft.title and not self.draft.passages:
            self.draft.title = clean(title)
        if role and (depth <= self.depth or self.role == "other"):
            self.role, self.depth = role, depth
        elif depth <= self.depth:
            self.role, self.depth = "other", depth
        self.title = clean(title)

    def add(self, text: str, kind: str = "text") -> None:
        text = clean(text)
        if not text or self.role == "skip":
            return
        if self.role == "references" and kind == "text":
            self.ref_lines += re.split(r"\s(?=\[\d{1,3}\]\s)", text)  # several entries typed in one paragraph
            return
        d = self.draft
        d.passages.append(Passage(f"p{len(d.passages) + 1}", self.role, self.title, text, kind))

    def done(self, refs: dict[str, Ref] | None = None) -> Draft:
        d = self.draft
        d.refs.update(refs or {})
        for i, line in enumerate(self.ref_lines, 1):
            r = plain_ref(line, i)
            d.refs.setdefault(r.id, r)
        if not d.passages:
            raise DraftError(f"{d.name}: no text found")
        if not any(p.role == "abstract" for p in d.passages):
            d.notes.append("No abstract was recognised, so numbers in the abstract were not compared with the text.")
        if not d.refs:
            d.notes.append("No reference list was recognised, so citations could not be followed.")
        return d


# --- Markdown and plain text ----------------------------------------------------------------------

def _inline_markdown(s: str) -> str:
    s = re.sub(r"!?\[([^\]@]*)\]\([^)]*\)(?:\{[^}]*\})?", r"\1", s)
    s = re.sub(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1", r"\2", s)
    s = re.sub(r"(?<![\w*])[*_](?=\S)([^*_]+?)(?<=\S)[*_](?![\w*])", r"\1", s)
    return re.sub(r"`([^`]*)`", r"\1", s).replace("\\%", "%")


def _markdown(text: str, path: Path) -> Draft:
    b, bibs = _Builder(path.name), []
    if m := re.match(r"---\n(.*?)\n(?:---|\.\.\.)\n", text, re.S):
        for name in re.findall(r"[\w./ -]+\.bib\b", m[1]):
            bibs.append(path.parent / name.split(":")[-1].strip().lstrip("- "))
        text = text[m.end():]
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"^(```|~~~).*?^\1[^\n]*$", "", text, flags=re.S | re.M)
    images = 0
    for block in re.split(r"\n\s*\n", text):
        block = block.strip("\n")
        while m := re.match(r"\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*(?:\n|$)", block):
            b.heading(_inline_markdown(m[2]), len(m[1]))
            block = block[m.end():].strip("\n")
        lines = block.splitlines()
        if not lines:
            continue
        m = re.match(r"\s*(?:\*\*|__)?([A-Za-z &]{4,40}?)[.:]?(?:\*\*|__)?[.:]?\s*$", lines[0])
        if m and role_of(m[1]) and (len(lines) > 1 or len(block) < 45):
            b.heading(m[1], 99)  # a bold line has no level: any real heading ends it
            lines = lines[1:]
            if not lines:
                continue
        elif m := re.match(r"\s*(?:\*\*|__)(Abstract|Summary)[.:]?(?:\*\*|__)[.:]?\s+(?=\S)", lines[0], re.I):
            b.heading(m[1], 99)
            lines[0] = lines[0][m.end():]
        if b.role == "references":
            entry: list[str] = []
            for line in lines:
                if entry and re.match(r"\s*(\[\d+\]|\d{1,3}[.)]\s|[-*\u2022]\s)", line):
                    b.add(_inline_markdown(" ".join(entry)))
                    entry = []
                entry.append(line)
            b.add(_inline_markdown(" ".join(entry)))
        elif sum("|" in x for x in lines) >= 2:
            rows = [x for x in lines if "|" in x and not re.fullmatch(r"[\s|:+-]+", x)]
            for line in [x for x in lines if "|" not in x]:
                b.add(_inline_markdown(line), "caption")
            b.add("\n".join(_inline_markdown(x.strip().strip("|")) for x in rows), "table")
        elif re.match(r"\s*!\[", lines[0]):
            images += 1
            caption = _inline_markdown(" ".join(lines))
            b.add(caption if labels(caption[:40]) else f"Figure {images}. {caption}", "caption")
        else:
            b.add(_inline_markdown(" ".join(lines)),
                  "caption" if re.match(r"[*_]*(Fig|Table)", lines[0].strip()) else "text")
    refs: dict[str, Ref] = {}
    if "@" in text:
        for bib in bibs or sorted(path.parent.glob("*.bib")):
            if bib.is_file():
                refs.update(bibtex(_text(bib)))
    return b.done(refs)


def _plain(text: str, path: Path) -> Draft:
    """Plain text: a short line that is a known section name becomes a heading."""
    lines = []
    for line in text.splitlines():
        known = len(line) < 60 and role_of(line) and not line.rstrip().endswith((".", ","))
        lines.append(f"\n# {clean(line)}\n" if known else line.replace("|", "\u00a6"))
    return _markdown("\n".join(lines), path)


# --- LaTeX ----------------------------------------------------------------------------------------

def _group(s: str, i: int) -> tuple[str, int]:
    """Text of the brace group that opens at ``s[i]`` and the position after it."""
    depth = 0
    for j in range(i, len(s)):
        if s[j] in "{}" and (j == 0 or s[j - 1] != "\\"):
            depth += 1 if s[j] == "{" else -1
            if depth == 0:
                return s[i + 1:j], j + 1
    return s[i + 1:], len(s)


def _argument(s: str, command: str) -> str:
    m = re.search(rf"\\{command}\*?\s*(?:\[[^\]]*\]\s*)?\{{", s)
    return _group(s, m.end() - 1)[0] if m else ""


_SYMBOLS = {r"\pm": "\u00b1", r"\times": "\u00d7", r"\leq": "\u2264", r"\geq": "\u2265", r"\le": "\u2264",
            r"\ge": "\u2265", r"\approx": "\u2248", r"\sim": "~", r"\mu": "\u00b5", r"\alpha": "\u03b1",
            r"\beta": "\u03b2", r"\gamma": "\u03b3", r"\delta": "\u03b4", r"\Delta": "\u0394", r"\circ": "\u00b0",
            r"\cdot": "\u00b7", r"\ldots": "...", r"\textendash": "\u2013", r"\S": "\u00a7"}


def _untex(s: str) -> str:
    s = re.sub(r"\\(?:vspace|hspace|label|bibliography|addbibresource|title|author|date|affiliation|includegraphics|bibliographystyle|cline|cmidrule|color|url)\*?"
               r"(?:\[[^\]]*\]|\([^)]*\))*\{[^{}]*\}", " ", s)
    s = re.sub(r"\\href\{[^{}]*\}", "", s)
    s = re.sub(r"\\num\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\(?:SI|qty)\{([^{}]*)\}\{([^{}]*)\}", lambda m: m[1] + " " + m[2].replace("\\percent", "%"), s)
    for k, v in _SYMBOLS.items():
        s = re.sub(re.escape(k) + r"(?![A-Za-z])", v, s)
    s = re.sub(r"\\([%&$#_{}])", lambda m: f"\0{ord(m[1])}\0", s)
    s = re.sub(r"\\['`^\"~=.]\{?([A-Za-z])\}?", r"\1", s)
    s = re.sub(r"\\[a-zA-Z]+\*?\s*(?:\[[^\]]*\])?", "", s)
    s = re.sub(r"\\[\\,;:! ]?", " ", s).replace("~", " ").replace("``", '"').replace("''", '"')
    s = re.sub(r"[{}$]", "", s).replace("---", "\u2014").replace("--", "\u2013")
    return re.sub("\0(\\d+)\0", lambda m: chr(int(m[1])), s)


def bibtex(text: str) -> dict[str, Ref]:
    refs: dict[str, Ref] = {}
    for m in re.finditer(r"@(\w+)\s*\{\s*([^,\s{}]+)\s*,", text):
        if m[1].lower() in ("comment", "string", "preamble"):
            continue
        body = _group(text, text.index("{", m.start()))[0]
        fields: dict[str, str] = {}
        for f in re.finditer(r"(?:^|,)\s*(\w+)\s*=\s*", body[body.index(",") :]):
            at = body.index(",") + f.end()
            value = (_group(body, at)[0] if body[at:at + 1] == "{" else
                     body[at + 1:].split('"')[0] if body[at:at + 1] == '"' else re.split(r"[,\n}]", body[at:])[0])
            fields.setdefault(f[1].lower(), clean(_untex(value)))
        first = re.split(r"\s+and\s+", fields.get("author", ""))[0]
        surname = first.split(",")[0] if "," in first else first.split(" ")[-1]
        year = (re.search(r"(19|20)\d\d", fields.get("year", "") or fields.get("date", "")) or [""])[0]
        parts = [fields.get("author", ""), f"({year})" if year else "", fields.get("title", ""),
                 fields.get("journal", "") or fields.get("booktitle", "")]
        refs[m[2]] = Ref(m[2], clean(". ".join(p.rstrip(".") for p in parts if p)) or m[2], None, surname, year,
                         find_doi(fields.get("doi", "")), fields.get("title", ""))
    return refs


def _include(text: str, base: Path, notes: list[str], depth: int = 0) -> str:
    text = re.sub(r"(?<!\\)%.*", "", text)

    def put(m: re.Match) -> str:
        p = (base / m[1].strip()).with_suffix("") if m[1].endswith(".tex") else base / m[1].strip()
        p = p.parent / (p.name + ".tex")
        if depth > 8 or not p.resolve().is_relative_to(base.resolve()) or not p.is_file():
            notes.append(f"Included file not read: {m[1]}")
            return ""
        return _include(_text(p), base, notes, depth + 1)

    return re.sub(r"\\(?:input|include|subfile)\{([^}]+)\}", put, text)


def _latex(text: str, path: Path) -> Draft:
    b = _Builder(path.name)
    text = _include(text, path.parent, b.draft.notes)
    refs: dict[str, Ref] = {}
    for m in re.finditer(r"\\(?:bibliography|addbibresource)(?:\[[^\]]*\])?\{([^}]+)\}", text):
        for name in m[1].split(","):
            bib = path.parent / (name.strip() if name.strip().endswith(".bib") else name.strip() + ".bib")
            if bib.resolve().is_relative_to(path.parent.resolve()) and bib.is_file():
                refs.update(bibtex(_text(bib)))
            else:
                b.draft.notes.append(f"Reference file not found: {name.strip()}")
    if m := re.search(r"\\begin\{thebibliography\}.*?\\end\{thebibliography\}", text, re.S):
        items = re.split(r"\\bibitem(?:\[[^\]]*\])?\{([^}]+)\}", m[0])
        for i, (key, body) in enumerate(zip(items[1::2], items[2::2]), 1):
            r = plain_ref(_untex(body.replace("\\end{thebibliography}", "").replace("\\newblock", " ")), i)
            refs[key] = Ref(key, r.text, None, r.surname, r.year, r.doi)
        text = text.replace(m[0], "")
    b.draft.title = clean(_untex(_argument(text, "title")))
    if m := re.search(r"\\begin\{document\}", text):
        text = text[m.end():]
    text = text.split("\\end{document}")[0]
    names, counts = {}, {"Figure": 0, "Table": 0}

    def floating(m: re.Match) -> str:
        kind = "Figure" if "fig" in m[1].lower() else "Table"
        counts[kind] += 1
        label = f"{kind} {counts[kind]}"
        for key in re.findall(r"\\label\{([^}]+)\}", m[0]):
            names[key] = label
        out = f"\n\n\x01{label}. {_argument(m[0], 'caption')}\n\n"
        for t in re.findall(r"\\begin\{(tabular[*xy]?|longtable)\}(.*?)\\end\{\1\}", m[0], re.S):
            body = re.sub(r"^(?:\[[^\]]*\])?(?:\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}){1,2}", "", t[1].strip())
            body = re.sub(r"\\(?:hline|toprule|midrule|bottomrule)", "", body)
            out += "\x02" + re.sub(r"(?<!\\)&", " | ", body).replace("\\\\", " ; ").replace("\n", " ") + "\n\n"
        return out

    text = re.sub(r"\\begin\{((?:wrap|sideways)?(?:figure|table)\*?|longtable)\}.*?\\end\{\1\}", floating, text, flags=re.S)
    text = re.sub(r"\\begin\{(equation|align|gather|eqnarray|multline|lstlisting|verbatim)(\*?)\}.*?\\end\{\1\2\}", " ",
                  text, flags=re.S)
    text = re.sub(r"\\\[.*?\\\]", " ", text, flags=re.S)
    text = re.sub(r"\\(?:[cC]ref|autoref)\{([^}]+)\}",
                  lambda m: ", ".join(names.get(k.strip(), "??") for k in m[1].split(",")), text)
    text = re.sub(r"\\ref\{([^}]+)\}", lambda m: names.get(m[1].strip(), " ??").split(" ")[-1], text)
    text = re.sub(r"\\[a-zA-Z]*cite[a-zA-Z]*\*?(?:\[[^\]]*\]){0,2}\{([^}]+)\}",
                  lambda m: "[" + "; ".join("@" + k.strip() for k in m[1].split(",")) + "]", text)
    text = re.sub(r"\\begin\{abstract\}", "\n\n\x03Abstract\x03\n\n", text)
    text = text.replace("\\abstract{", "\n\n\x03Abstract\x03\n\n{")
    text = re.sub(r"\\end\{abstract\}", "\n\n\x04\n\n", text)
    text = re.sub(r"\\(?:begin|end)\{[^}]*\}(?:\[[^\]]*\])?|\\item\b", "\n\n", text)
    depth = {"section": 1, "subsection": 2, "subsubsection": 3}
    parts = re.split(r"\\(section|subsection|subsubsection)\*?\s*(?:\[[^\]]*\])?(?=\{)", text)
    chunks = [(None, parts[0])] + list(zip(parts[1::2], parts[2::2]))
    for level, chunk in chunks:
        if level:
            title, at = _group(chunk, 0)
            b.heading(_untex(title), depth[level])
            chunk = chunk[at:]
        for para in re.split(r"\n\s*\n", chunk):
            para = para.strip()
            if para.startswith("\x03"):
                b.heading("Abstract", 1)
            elif para == "\x04":
                b.role, b.title, b.depth = "other", "", 99
            elif para[:1] in ("\x01", "\x02"):
                b.add(_untex(para[1:]), "caption" if para[0] == "\x01" else "table")
            else:
                b.add(_untex(para))
    return b.done(refs)


# --- Word -----------------------------------------------------------------------------------------

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _xml(z: zipfile.ZipFile, name: str) -> ElementTree.Element | None:
    try:
        info = z.getinfo(name)
    except KeyError:
        return None
    if info.file_size > MAX_XML:
        raise DraftError(f"{name} in the Word file is too large")
    data = z.read(info)
    if b"<!DOCTYPE" in data[:2000]:
        raise DraftError("the Word file holds a document type declaration, which Word never writes")
    return ElementTree.fromstring(data)


def _paragraph_text(p: ElementTree.Element) -> str:
    """Visible text. Deleted text is left out; superscript numbers after a word become [1,2] citation marks."""
    out: list[str] = []

    def walk(e: ElementTree.Element, raised: bool) -> None:
        if e.tag.endswith("}Fallback") or e.tag in (_W + "del", _W + "instrText", _W + "moveFrom"):
            return
        if e.tag == _W + "r":
            v = e.find(f"{_W}rPr/{_W}vertAlign")
            raised = v is not None and v.get(_W + "val") == "superscript"
        if e.tag == _W + "t" or e.tag.endswith("/math}t"):
            out.append(f"\x05{e.text or ''}\x06" if raised else e.text or "")
        elif e.tag in (_W + "tab", _W + "br", _W + "cr"):
            out.append(" ")
        elif e.tag == _W + "noBreakHyphen":
            out.append("-")
        for child in e:
            walk(child, raised)

    walk(p, False)
    s = re.sub("\x06\x05", "", "".join(out))
    s = re.sub("(?<=[a-z]{3})([.,;)]?)\x05\\s*(\\d{1,3}(?:\\s?[,\u2013-]\\s?\\d{1,3})*)\\s*\x06", r"\1[\2]", s)
    return re.sub("[\x05\x06]", "", s)


def _docx(path: Path) -> Draft:
    b = _Builder(path.name)
    try:
        with zipfile.ZipFile(path) as z:
            body, styles, footnotes = (_xml(z, f"word/{n}.xml") for n in ("document", "styles", "footnotes"))
    except (zipfile.BadZipFile, ElementTree.ParseError) as e:
        raise DraftError(f"{path.name} is not a readable Word file: {e}") from e
    if body is None:
        raise DraftError(f"{path.name} is not a Word document")
    level: dict[str, int] = {}
    for s in styles.iter(_W + "style") if styles is not None else ():
        name = s.find(_W + "name")
        if name is not None and (m := re.match(r"heading (\d)", name.get(_W + "val", "").lower())):
            level[s.get(_W + "styleId", "")] = int(m[1])
        elif name is not None and name.get(_W + "val", "").lower() == "title":
            level[s.get(_W + "styleId", "")] = 1
    if footnotes is not None and len(footnotes) > 2:
        b.draft.notes.append("Footnotes in the Word file were not read.")

    def walk(parent: ElementTree.Element) -> None:
        for e in parent:
            if e.tag == _W + "p":
                text = clean(_paragraph_text(e))
                style = e.find(f"{_W}pPr/{_W}pStyle")
                depth = level.get(style.get(_W + "val", "")) if style is not None else None
                if depth and text:
                    b.heading(text, depth)
                elif len(text) < 60 and not text.endswith((".", ",")) and role_of(text):
                    b.heading(text, 99)
                else:
                    b.add(text, "caption" if re.match(r"(Fig|Table)\S*\s?S?\d", text) else "text")
            elif e.tag == _W + "tbl":
                rows = [" | ".join(clean(" ".join(_paragraph_text(p) for p in c.iter(_W + "p")))
                                   for c in r.iter(_W + "tc")) for r in e.iter(_W + "tr")]
                b.add(" ; ".join(rows), "table")
            elif e.tag in (_W + "sdt", _W + "sdtContent", _W + "ins"):
                walk(e)

    root = body.find(_W + "body")
    walk(root if root is not None else body)
    return b.done()


# --- entry points ---------------------------------------------------------------------------------

def _text(path: Path) -> str:
    data = path.read_bytes()
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def read_draft(path: str | Path) -> Draft:
    path = Path(path)
    if not path.is_file():
        raise DraftError(f"no such file: {path}")
    kind = path.suffix.lower()
    if kind == ".docx":
        draft = _docx(path)
    elif kind in (".tex", ".latex"):
        draft = _latex(_text(path), path)
    elif kind in (".md", ".markdown", ".qmd", ".rmd"):
        draft = _markdown(_text(path).replace("\r\n", "\n"), path)
    elif kind in (".xml", ".nxml"):
        from .jats import jats
        draft = jats(path.read_bytes(), path.name)
        if not draft:
            raise DraftError(f"{path.name} is not an article in the XML format of PubMed Central")
    elif kind == ".txt":
        draft = _plain(_text(path).replace("\r\n", "\n"), path)
    else:
        raise DraftError(f"{path.name}: use the Word, LaTeX, Markdown or plain text file the paper is written in")
    draft.sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    return draft


def read_cited(path: Path) -> Draft:
    """A cited paper. A PDF also works when ``pdftotext`` is installed; layout does not matter here."""
    if path.suffix.lower() != ".pdf":
        return read_draft(path)
    if not shutil.which("pdftotext"):
        raise DraftError(f"{path.name}: reading PDF needs the program pdftotext (part of Poppler)")
    run = subprocess.run(["pdftotext", "-enc", "UTF-8", str(path.resolve()), "-"], capture_output=True, timeout=120)
    if run.returncode or not run.stdout.strip():
        raise DraftError(f"{path.name}: no text could be read from the PDF")
    return _plain(re.sub(r"-\n(?=[a-z])", "", run.stdout.decode("utf-8", "replace")).replace("\f", "\n\n"), path)
