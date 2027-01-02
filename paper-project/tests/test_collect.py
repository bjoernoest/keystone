import json

import pytest

from keystone_paper.cli import main
from keystone_paper.collect import dois, folder_name
from keystone_paper.extract import ITEMS, LINKS
from keystone_paper.jats import jats
from keystone_paper.llm import ModelError
from keystone_paper.paper import load
from keystone_paper.read import DraftError, read_draft


def article(doi="10.1234/a", title="Roots", extra="", data="GSE12345"):
    return f"""<?xml version="1.0"?><!DOCTYPE article PUBLIC "x" "y.dtd"><article xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-meta>
<article-id pub-id-type="pmc">1</article-id><article-id pub-id-type="doi">{doi.upper()}</article-id>
<title-group><article-title>{title} of <italic>Hordeum</italic></article-title></title-group>
<abstract><p>Deep roots protect barley yield.</p></abstract><abstract abstract-type="graphical"><p>Picture</p></abstract></article-meta></front>
<body><sec><title>Introduction</title><p>Roots matter <xref ref-type="bibr" rid="B1">Smith et al., 2020</xref>; yield too<sup><xref ref-type="bibr" rid="B2">2</xref>–<xref ref-type="bibr" rid="B4">4</xref></sup>.
It is old [<xref ref-type="bibr" rid="B1 B9">1</xref>], see <xref ref-type="fig" rid="F1">Figure 1</xref>.</p></sec>
<sec><title>Results</title><p>Deep roots saved 12% of the yield (Figure 1).<fig id="F1"><label>Figure 1.</label><caption><p>Yield.</p></caption></fig></p>{extra}</sec></body>
<back><sec sec-type="data-availability"><title>Data availability</title><p>All data are in GEO under {data}.</p></sec><ack><p>Thanks.</p></ack>
<ref-list>{"".join(f'<ref id="B{i}"><label>{i}</label><element-citation><person-group><name><surname>Smith{i}</surname><given-names>J</given-names></name></person-group>'
                   f'<article-title>Title {i}.</article-title><source>J Roots</source><year>202{i}</year><pub-id pub-id-type="doi">10.1234/R{i}</pub-id><pub-id pub-id-type="pmid">99</pub-id></element-citation></ref>'
                   for i in range(1, 5))}<ref id="B5"><mixed-citation>Lee K. Soil book. 1999. <ext-link xlink:href="https://doi.org/10.1234/Soil">link</ext-link></mixed-citation></ref></ref-list></back></article>""".encode()


def test_an_article_keeps_its_text_and_the_publishers_citations():
    d = jats(article(), "x")
    assert (d.title, d.doi) == ("Roots of Hordeum", "10.1234/a")
    intro = next(p for p in d.passages if p.role == "introduction")
    assert intro.text == "Roots matter Smith et al., 2020; yield too[2\u20134]. It is old [1], see Figure 1."
    assert [(intro.text[c.start:c.end], c.refs, c.missing) for c in d.cites(intro)] == [
        ("Smith et al., 2020", ["B1"], []), ("2", ["B2"], []), ("4", ["B3", "B4"], []), ("1", ["B1"], ["B9"])]
    assert [(p.role, p.text) for p in d.passages if p.role != "introduction"] == [
        ("abstract", "Deep roots protect barley yield."), ("results", "Deep roots saved 12% of the yield (Figure 1)."), ("results", "Figure 1. Yield."),
        ("methods", "All data are in GEO under GSE12345.")]
    assert d.refs["B1"].text == "Smith1 J. (2021). Title 1. J Roots" and d.refs["B1"].doi == "10.1234/r1" and d.refs["B5"].doi == "10.1234/soil"


def test_lists_of_dois(tmp_path):
    (tmp_path / "l.txt").write_text("# 10.1234/no\nhttps://doi.org/10.1234/A\n\n10.1234/b, 10.1234/c\n")
    (tmp_path / "l.bib").write_text("@article{x, doi = {10.1234/D(1)2}}\n")
    (tmp_path / "l.csv").write_text('title,doi\n"Roots, deep",10.1234/e\n')
    assert dois([str(tmp_path / "l.txt"), "10.1234/a"]) == ["10.1234/a", "10.1234/b", "10.1234/c"]
    assert dois([str(tmp_path / "l.bib")]) == ["10.1234/d(1)2"] and dois([str(tmp_path / "l.csv")]) == ["10.1234/e"]
    with pytest.raises(DraftError, match="not a file"):
        dois(["nofile.txt"])
    assert folder_name("10.1234/a:b(1)<2>/../c") == "10.1234_a_b_1_2_.._c"


class Web:
    def __init__(self, **papers):
        self.papers, self.asked = papers, []

    def get(self, url):
        self.asked.append(url)
        if "/search?" in url:
            n = url.split("10.1234%2F")[1].split("%22")[0]
            hit = {"doi": f"10.1234/{n}", "pmcid": "PMC" + str(ord(n[0])), "isOpenAccess": "N" if n == "closed" else "Y", "license": "cc by",
                   "pubTypeList": {"pubType": ["Retracted Publication"] if n == "c" else ["Journal Article"]}}
            return json.dumps({"resultList": {"result": [hit] if n in self.papers or n == "closed" else []}}).encode()
        return next(v for k, v in self.papers.items() if f"PMC{ord(k[0])}/" in url)


class M:
    name, goes_to, fail = "test", "nowhere", ()

    def ask(self, system, prompt):
        if any(f in prompt for f in self.fail):
            raise ModelError("gone")
        if system == ITEMS:
            return json.dumps({"claims": [{"quote": "Deep roots protect barley yield."}], "results": [{"quote": "Deep roots saved 12% of the yield (Figure 1)."}],
                               "datasets": [{"name": n, "quote": f"All data are in GEO under {n}."} for n in ("GSE12345", "GSE99999") if n in prompt]})
        return json.dumps({"claims": [{"id": "C1", "supported_by": ["R1"]}], "results": [{"id": "R1", "uses": ["D1"]}]} if system == LINKS else {"pairs": []})


@pytest.fixture
def collect(monkeypatch, tmp_path, capsys):
    web, model = Web(a=article("10.1234/a"), b=article("10.1234/b", "Soil"), c=article("10.1234/c", "Water", data="GSE99999")), M()
    monkeypatch.setattr("keystone_paper.cli.PublicWeb", lambda: web)
    monkeypatch.setattr("keystone_paper.cli.choose", lambda *a: model)

    def go(*args):
        code = main(["collect", *args, "--out", str(tmp_path / "set")])
        return code, "".join(capsys.readouterr())
    return go, web, model, tmp_path / "set"


def test_listing_needs_no_model(collect):
    go, web, _, out = collect
    code, text = go("10.1234/a", "10.1234/closed", "10.1234/none")
    assert code == 0 and "10.1234/closed: NOT USED, no open-access full text" in text and "10.1234/none: NOT USED, not in Europe PMC" in text
    assert "1 of 3 papers" in text and "cc by" in text and not list(out.glob("*/paper-graph.json"))


def test_graphs_are_built_and_joined(collect):
    go, _, _, out = collect
    code, text = go("10.1234/a", "10.1234/b", "10.1234/c", "--llm", "claude")
    assert code == 0 and "3 of 3 papers have a graph" in text
    one, all_ = load(out / "10.1234_a" / "paper-graph.json"), load(out / "together" / "paper-graph.json")
    assert (one["doi"], one["title"], one["license"]) == ("10.1234/a", "Roots of Hordeum", "cc by")
    assert [(d["accession"], d["sources"]) for d in all_["datasets"]] == [("GSE12345", ["p1", "p2"]), ("GSE99999", ["p3"])]
    assert [r["id"] for r in all_["results"] if r.get("retracted")] == ["p3.R1"] and any("is retracted" in n for n in all_["notes"])
    assert main(["score", str(out / "10.1234_a" / "paper-graph.json"), "--draft", str(out / "10.1234_a" / "paper.xml")]) == 0


def test_a_stopped_run_goes_on(collect):
    go, web, model, out = collect
    model.fail = ("Soil", "Deep roots")  # nothing can be read
    code, text = go("10.1234/a", "10.1234/b", "10.1234/c", "--llm", "claude")
    assert code == 1 and "Three papers in a row failed" in text and "0 of 3 papers" in text
    model.fail, asked = (), len(web.asked)
    assert go("10.1234/a", "10.1234/b", "--llm", "claude")[0] == 0 and len(web.asked) == asked  # not downloaded again
    graph = out / "10.1234_a" / "paper-graph.json"
    graph.write_text(json.dumps({**load(graph), "notes": ["NOT READ: Results."]}))  # part of it is missing
    text = go("10.1234/a", "10.1234/b", "--llm", "claude")[1]
    assert "Paper 1 of 2: Roots" in text and "Paper 2 of 2 is read already" in text


def test_the_paper_of_another_doi_is_refused(collect):
    go, web, _, _ = collect
    web.papers["a"] = article("10.1234/other")
    code, text = go("10.1234/a")
    assert code == 1 and "returned another paper" in text


def test_xml_that_is_no_article(tmp_path):
    (tmp_path / "a.xml").write_text("<x/>")
    with pytest.raises(DraftError, match="PubMed Central"):
        read_draft(tmp_path / "a.xml")
