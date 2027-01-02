import zipfile

import pytest

from keystone_paper.read import DraftError, bibtex, read_cited, read_draft

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def para(*runs, style=""):
    return f"<w:p>{f'<w:pPr><w:pStyle w:val={chr(34)}{style}{chr(34)}/></w:pPr>' if style else ''}{''.join(runs)}</w:p>"


def run(text, up=False):
    return f"<w:r>{'<w:rPr><w:vertAlign w:val=' + chr(34) + 'superscript' + chr(34) + '/></w:rPr>' if up else ''}<w:t>{text}</w:t></w:r>"


def docx(path, body, head=""):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", f"{head}<w:document {W}><w:body>{body}</w:body></w:document>")
        z.writestr("word/styles.xml", f'<w:styles {W}><w:style w:styleId="berschrift1"><w:name w:val="heading 1"/></w:style></w:styles>')
    return path


def test_word(tmp_path):
    d = read_draft(docx(tmp_path / "a.docx", "".join([
        para(run("Abstract")), para(run("Yield rose.")),
        para(run("1. Introduction"), style="berschrift1"), para(run("Roots matter"), run("1,2", True), run(". Plots of 5 m"), run("2", True), run(".")),
        para(run("Results"), style="berschrift1"),
        para(run("It rose "), "<w:del><w:r><w:delText>never</w:delText></w:r></w:del>", "<w:ins>" + run("by 14%") + "</w:ins>"),
        "<w:tbl><w:tr><w:tc>" + para(run("A")) + "</w:tc><w:tc>" + para(run("4.1")) + "</w:tc></w:tr></w:tbl>",
        para(run("References"), style="berschrift1"), para(run("Smith J. One. 2020")), para(run("Lee K. Two. 2021"))])))
    assert [(p.role, p.text) for p in d.passages] == [
        ("abstract", "Yield rose."), ("introduction", "Roots matter[1,2]. Plots of 5 m2."), ("results", "It rose by 14%"), ("results", "A | 4.1")]
    assert d.cites(d.passages[1])[0].refs == ["ref1", "ref2"]


def test_word_file_with_a_type_declaration_is_refused(tmp_path):
    with pytest.raises(DraftError, match="type declaration"):
        read_draft(docx(tmp_path / "a.docx", para(run("x")), '<!DOCTYPE x [<!ENTITY a "b">]>'))


TEX = r"""\documentclass{article} % 99\%
\begin{document}\title{Roots}
\begin{abstract}The allele raised yield by $18\%$ \cite{halv16}.\end{abstract}
\section{Introduction} Root depth matters \citep[see][p.~3]{halv16,mik18}. \input{more} \input{../secret}
\section{Results}\subsection{Yield} Yield rose by 14.2\,\% (\cref{fig:y}).
\begin{figure}\caption{Yield of \textbf{48} lines.}\label{fig:y}\end{figure}
\begin{table}\caption{Means}\begin{tabular}{l|r@{}r}\toprule A & 4.10 \\ \end{tabular}\end{table}
\bibliography{refs}\end{document}"""


def test_latex(tmp_path):
    (tmp_path / "secret.tex").write_text("SECRET")
    folder = tmp_path / "paper"
    folder.mkdir()
    (folder / "p.tex").write_text(TEX)
    (folder / "more.tex").write_text(r"From a second file \cite{nokey}.")
    (folder / "refs.bib").write_text('@article{halv16, author = {Halvorsen, K. and Brandt, L.}, title = {{Root} depth}, year = 2016, '
                                     'doi={10.5555/Inv.1}}\n@misc{mik18, author = "Tiina Mikkola", title = "Deep roots", date = {2018-01}}')
    d = read_draft(folder / "p.tex")
    text = {p.role + "/" + p.kind: p.text for p in d.passages}
    assert text["abstract/text"] == "The allele raised yield by 18% [@halv16]."
    assert text["introduction/text"] == "Root depth matters [@halv16; @mik18]. From a second file [@nokey]."
    assert text["results/text"] == "Yield rose by 14.2 % (Figure 1)."
    assert text["results/caption"].startswith("Table 1. Means") and "A | 4.10" in text["results/table"]
    assert (d.refs["halv16"].surname, d.refs["halv16"].year, d.refs["halv16"].doi) == ("Halvorsen", "2016", "10.5555/inv.1")
    assert "SECRET" not in str(d.passages) and any("../secret" in n for n in d.notes)


def test_bibtex_ignores_what_is_not_a_reference():
    assert list(bibtex("@comment{x, y}\n@string{a, b}\n@book{k1, title={T}}")) == ["k1"]


def test_markdown_and_text(tmp_path):
    (tmp_path / "a.md").write_text("# T\n\n**Abstract** It *works* [1].\n\n## 2. Results and discussion\n\n### Detail\n\nGood.\n\n"
                                   "![Yield by year](a.png)\n\n## Acknowledgements\n\nThanks.\n\n## References\n\n1. Smith J (2020)\n2. Lee K (2021)\n")
    d = read_draft(tmp_path / "a.md")
    assert [(p.role, p.text) for p in d.passages] == [("abstract", "It works [1]."), ("results", "Good."), ("results", "Figure 1. Yield by year")]
    assert list(d.refs) == ["ref1", "ref2"]
    (tmp_path / "a.txt").write_text("Abstract\nIt works [1].\nMethods\nWe did it.\nReferences\n[1] Smith J (2020)\n[2] Lee (2021)\n")
    t = read_draft(tmp_path / "a.txt")
    assert [p.role for p in t.passages] == ["abstract", "methods"] and len(t.refs) == 2


def test_unusable_files(tmp_path):
    (tmp_path / "a.pdf").write_bytes(b"%PDF")
    (tmp_path / "e.md").write_text("")
    (tmp_path / "b.docx").write_text("no zip")
    for name, why in [("a.pdf", "is written in"), ("e.md", "no text"), ("b.docx", "readable Word"), ("no.md", "no such file")]:
        with pytest.raises(DraftError, match=why):
            read_draft(tmp_path / name)
    with pytest.raises(DraftError):
        read_cited(tmp_path / "a.pdf")
