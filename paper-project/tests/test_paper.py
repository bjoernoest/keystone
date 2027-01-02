import copy
import json
import urllib.error

import pytest

from keystone_paper import cited, report
from keystone_paper.checks import recheck, score
from keystone_paper.cli import main
from keystone_paper.demo import Prepared, folder
from keystone_paper.extract import ITEMS, chunks, read_paper
from keystone_paper.llm import ModelError
from keystone_paper.paper import GraphError, build, load, new, save, validate
from keystone_paper.read import read_draft


@pytest.fixture
def demo(tmp_path, capsys):
    assert main(["demo", "--out", str(tmp_path)]) == 0
    capsys.readouterr()
    return tmp_path


@pytest.fixture
def paper(demo):
    return load(demo / "paper-graph.json")


@pytest.fixture
def draft():
    return read_draft(folder() / "draft.md")


def small(claims, results=(), papers=(), datasets=()):
    p = new("x")
    p["claims"] = [{"id": i, "quote": "q " + i, "section": "Discussion", "role": "discussion", "passage": "p1", "supported_by": list(s)}
                   for i, s in claims]
    for key, items in (("results", results), ("papers", papers)):
        p[key] = [{"id": i, "quote": "q " + i, "text": i, "section": "Results", "role": "results", "passage": "p1", "uses": list(u)}
                  for i, u in items]
    p["datasets"] = [{"id": d, "name": d} for d in datasets]
    return validate(p)


def rows(p):
    return {r["id"]: (r["low"], r["high"]) for r in score(p)["claims"]}


def kinds(p):
    return {(f["kind"], f["ids"][0]) for f in score(p)["findings"] if f["ids"]}


def test_the_example_shows_every_planted_problem(paper, draft):
    quote = {x["id"]: x.get("quote") or x["text"] for x in paper["claims"] + paper["papers"]}
    got = {(f["kind"], quote[f["ids"][0]][:24]) for f in score(paper, draft)["findings"]}
    assert got == {("unsupported", "DRO-b has no cost in wet"), ("circular", "Breeders can use DRO-b w"), ("circular", "Because the allele is sa"),
                   ("number", "The allele raised grain "), ("one-source", "Deep rooting also helped"), ("one-source", "Root depth is a main det"),
                   ("review", "Deep rooting is a promis"), ("uncited", "Yield losses from drough"),
                   ("different", "Root depth is a main det"), ("reference", "Saar E. Scoring roots in")}


def test_invented_quotes_are_thrown_away(paper):
    assert [r["quote"] for r in paper["rejected"]] == ["DRO-b doubles yield in every environment."]
    assert "doubles yield in every" not in json.dumps(paper["claims"])


def test_same_graph_same_report(paper, draft):
    assert report.html(paper, score(paper, draft)) == report.html(copy.deepcopy(paper), score(copy.deepcopy(paper), draft))


def test_shared_data_counts_once_and_unknown_data_gives_a_range():
    p = small([("C1", ["P1", "P2", "P3"])], papers=[("P1", ["D1"]), ("P2", ["D1"]), ("P3", [])], datasets=["D1"])
    assert rows(p) == {"C1": (1, 2)}
    p["papers"][2]["uses"] = [{"to": "D1", "by": "author"}]
    assert rows(p) == {"C1": (1, 1)} and ("one-source", "C1") in kinds(p)


def test_a_claim_has_the_evidence_of_the_claims_it_follows_from():
    p = small([("C1", ["C2"]), ("C2", ["R1", "R2"])], results=[("R1", ["D1"]), ("R2", ["D2"])], datasets=["D1", "D2"])
    assert rows(p) == {"C1": (2, 2), "C2": (2, 2)}


def test_a_circle_gives_no_support_but_one_finding():
    p = small([("C1", ["C2"]), ("C2", ["C3"]), ("C3", ["C1"])])
    assert rows(p) == {"C1": (0, 0), "C2": (0, 0), "C3": (0, 0)} and [k for k, _ in kinds(p)] == ["circular"]


def test_a_paper_without_a_results_section_has_its_claims_in_the_main_text():
    p = small([("C1", []), ("C2", ["R1"])], results=[("R1", [])])
    for x in p["claims"] + p["results"]:
        x["role"] = "other"
    assert kinds(p) == {("unsupported", "C1")}
    p["results"][0]["role"] = "results"
    assert kinds(p) == {("uncited", "C1")}


def test_repeated_claims_share_their_evidence():
    p = small([("C1", []), ("C2", ["R1"])], results=[("R1", [])])
    p["claims"][0]["same_as"] = "C2"
    assert rows(p) == {"C2": (1, 1)} and not kinds(p)
    p["claims"][1]["same_as"] = "C1"  # each names the other
    assert len(rows(p)) == 1


def test_a_retracted_paper_gives_no_support():
    p = small([("C1", ["P1"]), ("C2", ["P1", "P2"])], papers=[("P1", []), ("P2", [])])
    p["papers"][0]["retracted"] = True
    assert rows(p) == {"C1": (0, 0), "C2": (1, 1)}
    assert kinds(p) == {("retracted", "C1"), ("retracted", "C2")}


def test_recheck(paper):
    def ids(*x):
        return [s["quote"][:12] for s in recheck(paper, list(x))["sentences"]]
    assert ids("fig. 1") == ["Deeper roots", "Lines with D"]
    assert len(ids("Falkenberg rainout trial")) == 6  # both forms of the yield claim, the root claim and three results
    assert ids("ref4") == ["Deep rooting"]
    with pytest.raises(KeyError):
        recheck(paper, ["Figure 9"])


def test_retractions():
    p = small([("C1", ["P1"])], papers=[("P1", []), ("P2", []), ("P3", []), ("P4", [])])
    for i, x in enumerate(p["papers"]):
        x["doi"] = "" if i == 3 else f"10.5555/a({i})"

    def fetch(url):
        assert url.startswith("https://api.crossref.org/works/10.5555%2Fa%28")
        if "%282%29" in url:
            raise urllib.error.HTTPError(url, 404, "", {}, None)
        return {"message": {"updated-by": [{"type": "retraction"}] if "%280%29" in url else [{"type": "correction"}]}}
    cited.check_retractions(p, fetch)
    assert [x.get("retracted") for x in p["papers"]] == [True, False, None, None]
    assert "no answer for 2 of 4" in p["notes"][0]


def test_cited_files_are_matched_or_reported(tmp_path):
    papers = [{"id": "paper:ref1", "text": "Smith. Roots of barley under drought. 2020", "doi": ""},
              {"id": "paper:lee18", "text": "Lee", "doi": "10.5555/x"}, {"id": "paper:ref3", "text": "Roe", "doi": ""}]
    (tmp_path / "some file.md").write_text("# Roots of barley under drought\n\nWe looked at data.")
    (tmp_path / "b.txt").write_text("A paper. doi:10.5555/X\n")
    (tmp_path / "ref3.md").write_text("Text.")
    (tmp_path / "other.md").write_text("Nothing known.")
    (tmp_path / "bad.docx").write_text("x")
    pairs, problems = cited.match(tmp_path, papers)
    assert {(p["id"], t.name) for p, t in pairs} == {("paper:ref1", "some file.md"), ("paper:lee18", "b.txt"), ("paper:ref3", "ref3.md")}
    assert len(problems) == 2


def test_a_guessed_dataset_match_is_marked(tmp_path, paper):
    from keystone_paper.extract import read_cited_paper
    (tmp_path / "a.md").write_text("## Methods\n\nWe used the same Nordic lines as before. Data came from the Alpha Survey.")

    class M(Prepared):
        def ask(self, system, prompt):
            return json.dumps({"datasets": [{"name": "x", "quote": "We used the same Nordic lines as before.", "same_as": "D2"},
                                            {"name": "Alpha Survey", "quote": "Data came from the Alpha Survey.", "same_as": "D1"},
                                            {"name": "Beta", "quote": "Data came from Beta.", "same_as": None}]})
    item = next(p for p in paper["papers"] if p["id"] == "paper:ref4")
    read_cited_paper(paper, item, read_draft(tmp_path / "a.md"), M(), 9000)
    assert [(u["to"], "match" in u) for u in item["uses"]] == [("D2", True), ("D1", True)]
    assert "please check" in report.markdown(paper, score(paper))


def test_a_part_that_fails_is_reported_at_the_top(draft):
    class M(Prepared):
        def ask(self, system, prompt):
            if system == ITEMS and "## Discussion" in prompt:
                raise ModelError("server gone")
            return super().ask(system, prompt)
    p = read_paper(draft, M(), 1000)
    assert any(n.startswith("NOT READ: ") and "Discussion" in n for n in p["notes"])
    assert "This report is incomplete" in report.markdown(p, score(p, draft)).split("## Look")[0]

    class Dead(Prepared):
        def ask(self, system, prompt):
            raise ModelError("server gone")
    with pytest.raises(ModelError):
        read_paper(draft, Dead(), 1000)


def test_strange_answers_do_no_harm(draft):
    class M(Prepared):
        def ask(self, system, prompt):
            if system == ITEMS:
                return json.dumps({"claims": ["x", {"quote": 5}, {"quote": "Deeper roots explain the yield gain."}], "results": None, "datasets": {}})
            return json.dumps({"claims": [{"id": "C1", "supported_by": ["C1", "C9", 4, "D1"], "same_as": "C1", "not_support": "x"}, {"id": ["C1"]}]})
    p = validate(read_paper(draft, M(), 40_000))
    assert p["claims"][0]["supported_by"] == [] and "same_as" not in p["claims"][0]


def test_chunks_lose_nothing(draft):
    for size in (100, 600, 10_000):
        assert [p.id for c in chunks(draft.passages, size) for p in c] == [p.id for p in draft.passages]


@pytest.mark.parametrize("edit, why", [
    (lambda p: p["claims"][0]["supported_by"].append("R99"), "R99"), (lambda p: p["results"][0]["uses"].append("R2"), "not a known dataset"),
    (lambda p: p["claims"][0].update(same_as="R1"), "not a claim"), (lambda p: p["results"].append({"id": "C1", "quote": "x"}), "twice"),
    (lambda p: p["claims"][0].pop("quote"), "needs 'quote'"), (lambda p: p.update(format=9), "version")])
def test_hand_edits_are_checked(demo, paper, edit, why):
    edit(paper)
    save(paper, demo / "edited.json")
    with pytest.raises(GraphError, match=why):
        load(demo / "edited.json")


def test_command_line(demo, capsys, tmp_path):
    graph = str(demo / "paper-graph.json")
    draft = tmp_path / "new.md"
    draft.write_text((folder() / "draft.md").read_text("utf-8").replace("by 18%", "by 14%"), "utf-8")
    assert main(["score", graph, "--draft", str(draft), "--out", str(tmp_path / "o"), "--db", str(tmp_path / "paper.rl")]) == 0
    out = capsys.readouterr().out
    assert "no longer says this" in out and "nowhere else" not in out
    assert main(["score", graph, "--db", str(tmp_path / "paper.rl")]) in (0, 1)
    assert main(["recheck", graph, "Figure 9"]) == 1
    assert "Known figures" in capsys.readouterr().err
    assert main(["read", str(draft), "--llm", "claude", "--out", str(demo)]) == 2  # does not overwrite corrections
    assert main(["outline", str(draft)]) == 0


def test_the_graph_can_be_saved_as_a_database(paper, tmp_path):
    g = build(paper, str(tmp_path / "p.rl"))
    assert {n["kind"] for n in g.nodes()} == {"Claim", "Result", "Dataset", "Paper", "Figure"} and all(e.get("evidence") for e in g.edges())
    g.close()


def test_text_from_a_paper_cannot_become_code_in_the_report(paper):
    paper["claims"][0]["quote"] = "</script><img src=x onerror=alert(1)>"
    page = report.html(paper, score(paper))
    assert "<img" not in page and page.count("</script>") == 1
