import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import unquote_plus

import pytest

from keystone_paper import cited, jats, lookup, report
from keystone_paper.checks import score
from keystone_paper.cli import main
from keystone_paper.compare import COMPARE, _passages, compare
from keystone_paper.extract import CITED
from keystone_paper.paper import link, new, validate
from keystone_paper.read import read_draft

SMITH = {"DOI": "10.1234/Smith", "title": ["Deep <i>roots</i> protect barley yield"], "author": [{"family": "Smith"}],
         "issued": {"date-parts": [[2020]]}, "published-online": {"date-parts": [[2019, 12]]}, "container-title": ["J Roots"]}
OTHER = {"DOI": "10.1234/other", "title": ["Milk prices in alpine villages"], "author": [{"family": "M\u00fcller"}], "issued": {"date-parts": [[2011]]}}


class Web:
    """Answers from a table of works, DOIs known elsewhere, Europe PMC hits and full texts."""

    def __init__(self, works=(), found=(), elsewhere=(), hits=(), texts=None, down=()):
        self.works = {w["DOI"].lower(): w for w in works}
        self.found, self.elsewhere, self.hits, self.texts, self.down, self.asked = found, elsewhere, hits, texts or {}, down, []

    def get(self, url):
        url = unquote_plus(url)
        self.asked.append(url)
        if any(d in url for d in self.down):
            raise lookup.Unreachable("no answer")
        if "crossref.org/works/" in url:
            w = self.works.get(url.split("/works/")[1].lower())
            return json.dumps({"message": w}).encode() if w else None
        if "crossref.org/works?" in url:
            return json.dumps({"message": {"items": list(self.found)}}).encode()
        if "doi.org/api" in url:
            return b'{"responseCode": 1}' if url.split("handles/")[1] in self.elsewhere else None
        if "/search?" in url:
            return json.dumps({"resultList": {"result": list(self.hits)}}).encode()
        if "ncbi.nlm" in url:
            return self.texts.get("ncbi" + url.split("id=")[1])
        return self.texts.get(url.split("/rest/")[1].split("/")[0])


def status(text, web, doi=""):
    item = {"id": "paper:ref1", "text": text, "doi": doi}
    lookup.check_reference(item, web)
    return item["reference"]["status"], " ".join(item["reference"]["problems"])


GOOD = "Smith J. Deep roots protect barley yield. J Roots (2020)"


def test_a_right_reference_fits():
    web = Web([SMITH])
    assert status(GOOD + ". doi:10.1234/smith", web, "10.1234/smith")[0] == "ok"
    assert status(GOOD.replace("2020", "2019"), web, "10.1234/smith")[0] == "ok"  # online one year, printed the next
    assert status("Smith J. J Roots 12, 5-9 (2020)", web, "10.1234/smith")[0] == "ok"  # a style without titles


@pytest.mark.parametrize("text, problem", [
    (GOOD.replace("2020", "2016"), "year is registered as 2019 or 2020"), (GOOD.replace("Smith", "Jones"), "first author is registered as Smith"),
    (GOOD.replace("protect barley", "raise wheat"), "title is registered differently")])
def test_wrong_details(text, problem):
    got = status(text, Web([SMITH]), "10.1234/smith")
    assert got[0] == "details" and problem in got[1]


def test_wrong_and_invented_dois():
    assert status(GOOD, Web([OTHER], found=[SMITH]), "10.1234/other") == ("doi-wrong", "the reference fits doi:10.1234/smith")
    assert status(GOOD, Web([OTHER]), "10.1234/other")[0] == "doi-wrong"
    assert status(GOOD, Web(), "10.1234/invented")[0] == "doi-missing"
    assert status(GOOD, Web(elsewhere=["10.1234/arxiv"]), "10.1234/arxiv")[0] == "elsewhere"


def test_references_without_a_doi():
    assert status(GOOD, Web(found=[OTHER, SMITH]))[0] == "ok"
    assert status(GOOD, Web(found=[OTHER]))[0] == "not-found"
    assert status("M\u00fcller A. Milk prices in alpine villages (2011)", Web(found=[OTHER]))[0] == "ok"


def test_no_answer_is_not_a_finding():
    assert status(GOOD, Web(down=["crossref"]), "10.1234/smith")[0] == "unchecked"
    assert status(GOOD, Web(down=["doi.org"]), "10.1234/x")[0] == "unchecked"


JATS = b"""<?xml version="1.0"?><!DOCTYPE article PUBLIC "x" "y.dtd"><article><front><abstract><p>Short <italic>abstract</italic>.</p></abstract></front>
<body><sec><title>Results</title><p>Roots saved 12% of the yield <xref>[1]</xref>.</p><sec><title>Detail</title><p>More.</p></sec>
<table-wrap><label>Table 1</label><caption><p>Means</p></caption><table><tr><th>A</th><td>4.1</td></tr></table></table-wrap></sec></body>
<back><ref-list><ref><p>Hidden</p></ref></ref-list></back></article>"""


def test_pubmed_central_helps_when_europe_pmc_fails():
    web = Web(hits=[{"doi": "10.1234/smith", "pmcid": "PMC1", "isOpenAccess": "Y"}], texts={"ncbi1": JATS}, down=["fullTextXML"])
    assert lookup.find_text("10.1234/smith", web)[1] == "full text" and lookup.fetch_paper("10.1234/smith", web)[0] == JATS


def test_full_text_or_abstract():
    hit = {"doi": "10.1234/SMITH", "pmcid": "PMC1", "isOpenAccess": "Y", "abstractText": "<b>An abstract</b> " + "with many words " * 8}
    text, kind = lookup.find_text("10.1234/smith", Web(hits=[hit], texts={"PMC1": JATS}))
    assert kind == "full text" and [(p.role, p.text) for p in text.passages] == [
        ("abstract", "Short abstract."), ("results", "Roots saved 12% of the yield [1]."), ("results", "More."), ("results", "Table 1. Means"),
        ("results", "A | 4.1")]
    for h in ({**hit, "isOpenAccess": "N"}, {**hit, "pmcid": "../x"}):
        web = Web(hits=[h], texts={"PMC1": JATS})
        text, kind = lookup.find_text("10.1234/smith", web)
        assert kind == "abstract" and text.passages[0].text.startswith("An abstract with") and len(web.asked) == 1
    assert lookup.find_text("10.1234/smith", Web(hits=[{**hit, "doi": "10.1234/other"}])) is None  # never the text of another paper
    assert jats.jats(JATS.replace(b'"y.dtd"', b'"y.dtd" [<!ENTITY a "b">]'), "x") is None


class M:
    name, goes_to = "test", "nowhere"

    def __init__(self, *checks):
        self.checks, self.prompts = checks, []

    def ask(self, system, prompt):
        self.prompts.append(prompt)
        return json.dumps({"checks": self.checks} if system == COMPARE else {"datasets": []})


@pytest.fixture
def setup(tmp_path):
    (tmp_path / "d.md").write_text("## Abstract\n\nRoots saved 30% of the yield [1]. Wheat does it too [1, 2].\n\n## Discussion\n\nIt works.\n\n## References\n\n"
                                   f"1. {GOOD} doi:10.1234/smith\n2. Lee K. Wheat roots (2018)\n")
    draft = read_draft(tmp_path / "d.md")
    p = new("d.md")
    p["claims"] = [{"id": f"C{i}", "quote": q, "section": "Abstract", "role": "abstract", "passage": "p1", "supported_by": [link("paper:" + r, "citation") for r in refs]}
                   for i, (q, refs) in enumerate([("Roots saved 30% of the yield", ["ref1"]), ("Wheat does it too [1, 2].", ["ref1", "ref2"])], 1)]
    p["papers"] = [{"id": "paper:" + r.id, "text": r.text, "doi": r.doi, "uses": []} for r in draft.refs.values()]
    return validate(p), draft, jats.jats(JATS, "x")


def verdicts(p):
    return [x["check"]["verdict"] for c in p["claims"] for x in c["supported_by"] if "check" in x]


def test_a_verdict_needs_a_sentence_from_the_cited_paper(setup):
    p, draft, text = setup
    compare(p, draft, p["papers"][0], text, "full text", M(
        {"id": "C1", "verdict": "contradicted", "quote": "Roots saved nothing at all."}, {"id": "C2", "verdict": "sure", "quote": "x"}), 9000)
    assert verdicts(p) == ["unchecked", "unchecked"]
    assert "without a sentence" in p["claims"][0]["supported_by"][0]["check"]["why"]


def test_a_failed_citation_gives_no_support_until_the_author_says_so(setup):
    p, draft, text = setup
    m = M({"id": "C1", "verdict": "different", "quote": "Roots saved 12% of the yield [1].", "difference": "12%, not 30%."},
          {"id": "C2", "verdict": "supported", "quote": "Roots saved 12% of the yield [1]."})
    compare(p, draft, p["papers"][0], text, "full text", m, 9000)
    assert "C1 Roots saved 30% of the yield [1]. (this paper is [1])" in m.prompts[0]  # the whole sentence, and its citation mark
    r = score(p)
    first = r["findings"][0]
    assert first["kind"] == "different" and "12%, not 30%." in first["text"] and "no other pieces of evidence left" in first["text"]
    assert [(c["id"], c["high"]) for c in r["claims"]] == [("C1", 0), ("C2", 2)]
    assert not [f for f in r["findings"] if f["kind"] == "unsupported"]  # one finding for one problem
    assert "says something different" in report.markdown(p, r)
    p["claims"][0]["supported_by"][0]["by"] = "author"
    assert score(p)["claims"][0]["high"] == 1


def test_a_number_that_is_not_in_the_cited_paper(setup):
    p, draft, text = setup
    say = {"id": "C1", "verdict": "supported", "quote": "Roots saved 12% of the yield [1]."}
    compare(p, draft, p["papers"][0], text, "full text", M(say), 9000)
    assert [f["title"] for f in score(p)["findings"] if f["kind"] == "cited-number"] == ["30% is not in the cited paper"]
    compare(p, draft, p["papers"][0], text, "abstract", M(say), 9000)  # an abstract leaves numbers out
    assert not [f for f in score(p)["findings"] if f["kind"] == "cited-number"]


def test_the_best_passages_are_sent_when_the_paper_is_long(tmp_path):
    (tmp_path / "p.md").write_text("\n\n".join(f"Filler number {i} about the general matter." for i in range(200)) + "\n\nBarley roots reach deep water.\n")
    chosen, whole = _passages(read_draft(tmp_path / "p.md"), ["Deep barley roots"], 1000)
    assert not whole and any("Barley roots" in p.text for p in chosen) and sum(len(p.text) for p in chosen) < 1000


def test_all_together(setup):
    p, draft, _ = setup
    web = Web([{**SMITH, "updated-by": [{"type": "retraction"}]}], hits=[{"doi": "10.1234/smith", "pmcid": "PMC1", "isOpenAccess": "Y"}], texts={"PMC1": JATS})
    m = M({"id": "C1", "verdict": "supported", "quote": "Roots saved 12% of the yield [1]."})
    cited.check_citations(p, draft, {}, m, 9000, web)
    assert p["papers"][0]["retracted"] and p["papers"][1]["reference"]["status"] == "not-found"
    assert verdicts(p) == ["supported", "unchecked", "unchecked"]
    kinds = [(f["kind"], f["ids"][0]) for f in score(p)["findings"]]
    assert ("reference", "paper:ref2") in kinds and ("retracted", "C1") in kinds
    assert not any("Wheat does it too" in u for u in web.asked)  # sentences of the draft are never sent to a registry
    assert validate(json.loads(json.dumps(p)))


def test_the_users_own_file_is_used_before_the_web(setup):
    p, draft, text = setup
    web = Web([SMITH])
    cited.check_citations(p, draft, {"paper:ref1": text}, M({"id": "C1", "verdict": "supported", "quote": "Roots saved 12% of the yield [1]."}), 9000, web)
    assert verdicts(p)[0] == "supported" and not any("ebi.ac.uk" in u for u in web.asked)


def test_public_web(monkeypatch):
    replies, waits = [], []
    monkeypatch.setattr(lookup.time, "sleep", waits.append)

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(replies.pop(0) if replies else 200)
            self.send_header("Retry-After", "7")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *a):
            pass
    s = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    url, web = f"http://127.0.0.1:{s.server_port}/x", lookup.PublicWeb()
    replies[:] = [404]
    assert web.get(url) is None
    replies[:] = [429, 500]
    assert web.get(url) == b"{}" and 7 in waits
    replies[:] = [403] * 9
    for _ in range(5):
        with pytest.raises(lookup.Unreachable):
            web.get(url)
    assert len(replies) == 6  # three failures, then it stops asking
    s.shutdown()
    s.server_close()


def test_references_command(tmp_path, monkeypatch, capsys):
    (tmp_path / "d.md").write_text(f"Text [1].\n\n## References\n\n1. {GOOD} doi:10.1234/smith\n2. Lee K. Wheat roots (2018)\n")
    monkeypatch.setattr("keystone_paper.cli.PublicWeb", lambda: Web([SMITH]))
    assert main(["references", str(tmp_path / "d.md")]) == 0
    out = capsys.readouterr().out
    assert "ref1: fits" in out and "ref2: NOT FOUND" in out and "2 references, 1 to look at" in out


@pytest.mark.skipif(not os.environ.get("KEYSTONE_PAPER_LIVE"), reason="asks the public services; set KEYSTONE_PAPER_LIVE=1")
def test_live_services():
    web = lookup.PublicWeb()
    right = "Jumper J, Evans R, et al. Highly accurate protein structure prediction with AlphaFold. Nature 596, 583-589 (2021)."
    doi = "10.1038/s41586-021-03819-2"
    assert status(right, web, doi)[0] == "ok"
    assert status(right, web)[0] == "ok"  # found without its DOI
    assert status(right.replace("2021", "2017"), web, doi)[0] == "details"
    assert status("Smith J. Milk prices in alpine villages (1997)", web, doi)[0] == "doi-wrong"
    assert status("Smith J. Milk prices in alpine villages (1997)", web, "10.1038/this-does-not-exist-9")[0] == "doi-missing"
    assert status("Vaswani A. Attention is all you need (2017)", web, "10.48550/arxiv.1706.03762")[0] == "elsewhere"
    text, kind = lookup.find_text(doi, web)
    assert kind == "full text" and len(text.passages) > 20 and any(p.role == "results" or p.role == "methods" for p in text.passages)
    wanted = ["10.1038/s41586-021-03819-2", "10.1186/s13059-014-0550-8", "10.1371/journal.pmed.0020124", "10.1093/nar/gkaa994", "10.1016/S0140-6736(97)11096-0", "10.1234/none", "10.1371/journal.pone.0185809", "10.1186/s12870-019-1899-3"]
    for doi in wanted:
        try:
            got = lookup.fetch_paper(doi.lower(), web)
        except lookup.Unreachable as e:
            got = str(e)
        if isinstance(got, str):
            print(doi, got)
            continue
        d = jats.jats(got[0], "x")
        marks = [c for p in d.passages for c in d.cites(p)]
        roles = {}
        for p in d.passages:
            roles[p.role] = roles.get(p.role, 0) + len(p.text)
        sample = next((p.text[max(0, c.start - 70):c.end + 20], c.refs) for p in d.passages for c in d.cites(p))
        print(f"{doi} | {d.title} | {d.doi} | {got[1].get('license')} | {roles} | refs {len(d.refs)} with doi {sum(bool(r.doi) for r in d.refs.values())} title "
              f"{sum(bool(r.title) for r in d.refs.values())} | marks {len(marks)} unresolved {sum(bool(c.missing) for c in marks)} | {sample} | {next(iter(d.refs.values())).text}")
        assert d.doi == doi and d.refs and len(marks) > 5 and "abstract" in roles
    item = {"id": "paper:x", "text": "x", "doi": "10.1021/am300292v"}
    cited.check_retractions({"papers": [item], "notes": []})
    assert item["retracted"] is True
    print("live services: all checks passed")
