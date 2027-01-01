import copy
import json

import pytest

from keystone_paper.checks import recheck, score
from keystone_paper.cli import main
from keystone_paper.combine import MATCH, accession, carry_over, combine
from keystone_paper.demo import folder
from keystone_paper.llm import ModelError
from keystone_paper.paper import GraphError, load, validate


def graph(name, claims=(), results=(), datasets=(), papers=(), doi="", title=""):
    """claims and results: (id, text, links). datasets: (id, name). papers: (id, text, doi, links)."""
    def item(i, q, rel, to):
        return {"id": i, "quote": q, "section": "Results", "role": "discussion", "passage": "p1", rel: list(to)}
    return validate({"format": 1, "draft": str(name), "draft_sha256": str(name), "model": "", "title": title, "doi": doi,
                     "claims": [item(i, q, "supported_by", to) for i, q, to in claims],
                     "results": [{**item(i, q, "uses", to), "shown_in": ["Figure 1"]} for i, q, to in results],
                     "datasets": [{"id": i, "name": n, "quote": n} for i, n in datasets],
                     "papers": [{"id": "paper:" + i, "text": t, "doi": d, "retracted": None, "uses": list(to)} for i, t, d, to in papers]})


SAME = "Deep roots protect barley yield under drought."


def one(name, data, **k):
    return graph(name, [("C1", SAME, ["R1"])], [("R1", "It rose.", ["D1"])], [("D1", data)], **k)


def decide(p, kind, decision):
    for s in p["suggestions"]:
        if s["kind"] == kind:
            s["decision"] = decision
    return p


def rows(p):
    return {r["id"]: (r["low"], r["high"]) for r in score(validate(p))["claims"]}


def test_the_same_public_data_counts_once_across_papers():
    p = combine([one("a", "Panel (GSE12345)"), one("b", "GSE12345 expression data")])
    assert [(d["accession"], d["sources"], d["aliases"]) for d in p["datasets"]] == [("GSE12345", ["p1", "p2"], ["GSE12345 expression data"])]
    assert rows(p) == {"p1.C1": (1, 1), "p2.C1": (1, 1)}  # not joined until somebody decides
    assert rows(decide(p, "claim", "same")) == {"p1.C1": (1, 1)}
    f = score(p)["findings"]
    assert [x["title"] for x in f] == ["Said by 2 papers, one source"] and "Panel (GSE12345)" in f[0]["text"]


def test_different_public_data_is_independent():
    p = decide(combine([one("a", "GSE12345"), one("b", "GSE99999")]), "claim", "same")
    assert rows(p) == {"p1.C1": (2, 2)} and not score(p)["findings"]


def test_data_that_may_be_the_same_gives_a_range_until_decided():
    p = decide(combine([one("a", "Nordic Barley Panel"), one("b", "the nordic barley panel")]), "claim", "same")
    assert [s["why"] for s in p["suggestions"] if s["kind"] == "dataset"] == ["same name"]
    assert rows(p) == {"p1.C1": (1, 2)}
    assert rows(decide(copy.deepcopy(p), "dataset", "different")) == {"p1.C1": (2, 2)}
    assert rows(decide(p, "dataset", "same")) == {"p1.C1": (1, 1)}


def test_accession_numbers():
    def a(name, quote=""):
        return accession({"name": name, "quote": quote})
    assert a("GSE12345.2") == "GSE12345" and a("our lines", "deposited as PRJEB777") == "PRJEB777" and a("doi:10.5061/Dryad.x1") == "doi:10.5061/dryad.x1"
    assert a("our lines", "GSE12345 and GSE99999") == "" and a("field trial 2021") == ""


CITES = ("ref7", "Halvorsen K. Root depth predicts barley yield under drought. (2016)", "10.1234/h")


@pytest.mark.parametrize("doi, title", [("10.1234/H", ""), ("", "Root depth predicts barley yield under drought")])
def test_a_cited_paper_that_is_in_the_set_brings_its_own_evidence(doi, title):
    first = one("a", "GSE12345", doi=doi, title=title)
    second = graph("b", [("C1", "Breeders should select for roots.", ["paper:ref7", "R1"])], [("R1", "Good.", ["D1"])], [("D1", "GSE12345")],
                   [(*CITES[:2], CITES[2] if doi else "", [])])
    p = combine([first, second])
    assert rows(p)["p2.C1"] == (1, 1)  # the cited paper and the own result use the same data
    assert {x["id"] for x in recheck(validate(p), ["p1 Figure 1"])["sentences"]} == {"p1.C1", "p2.C1", "p1.R1"}
    p["papers"][0]["retracted"] = True
    p = combine([first, validate({**second, "papers": [{**second["papers"][0], "retracted": True}]})])
    assert p["results"][0]["retracted"] and rows(p)["p1.C1"] == (0, 0)  # the retraction reaches its own claims


def test_cited_papers_are_joined_by_doi_but_never_by_a_wrong_one():
    def g(n, text, doi, **k):
        x = graph(n, [("C1", f"Claim {n} alone.", ["paper:r1"])], papers=[("r1", text, doi, [])])
        x["papers"][0].update(k)
        return x
    p = combine([g("a", "Smith 2020", "10.1234/s"), g("b", "Smith J. Roots. 2020", "10.1234/S"), g("c", "Lee. Soil. 2011", "10.1234/s", reference={"status": "doi-wrong"}),
                 g("d", "Roe. Water. 2012", "10.1234/bad", reference={"status": "doi-wrong"}, doi_right="10.1234/s")])
    assert [(x["id"], x["sources"]) for x in p["papers"]] == [("paper:10.1234/s", ["p1", "p2", "p4"]), ("paper:p3.r1", ["p3"])]


def test_a_preprint_and_its_journal_version_are_suggested():
    t = "Smith J. Deep roots of spring barley protect grain yield. {} (20{})"
    p = decide(combine([graph("a", [("C1", SAME, ["paper:r1"])], papers=[("r1", t.format("bioRxiv", 19), "10.1101/1", [])]),
                        graph("b", [("C1", SAME, ["paper:r1"])], papers=[("r1", t.format("J Roots", 20), "10.1234/2", [])])]), "claim", "same")
    assert rows(p) == {"p1.C1": (1, 2)} and rows(decide(p, "paper", "same")) == {"p1.C1": (1, 1)}


def test_opposite_claims():
    p = combine([one("a", "GSE12345"), one("b", "GSE12345")])
    f = score(decide(p, "claim", "opposite"))["findings"]
    assert f[0]["kind"] == "disagree" and "Both use GSE12345" in f[0]["text"] and len(rows(p)) == 2


def test_claims_of_one_paper_are_never_matched_with_each_other():
    g = graph("a", [("C1", SAME, []), ("C2", SAME[:-1] + " too.", [])])
    assert combine([g, graph("b", [("C1", "Milk is white.", [])])])["suggestions"] == []


class M:
    name, goes_to = "m", "nowhere"

    def __init__(self, relation):
        self.relation = relation

    def ask(self, system, prompt):
        assert system == MATCH and "one paper: " + SAME in prompt
        if not self.relation:
            raise ModelError("gone")
        return json.dumps({"pairs": [{"id": "S1", "relation": self.relation}, {"id": "S99", "relation": "same"}]})


@pytest.mark.parametrize("says, left", [("same", ["same"]), ("opposite", ["opposite"]), ("different", []), ("nonsense", []), (None, ["same"])])
def test_the_model_only_proposes(says, left):
    p = combine([one("a", "GSE12345"), one("b", "GSE99999")], M(says))
    assert [s["relation"] for s in p["suggestions"]] == left and all(s["decision"] is None for s in p["suggestions"])


def test_decisions_survive_when_papers_are_added_in_another_order():
    a, b, c = one("a", "Nordic Barley Panel"), one("b", "Nordic Barley Panel"), one("c", "GSE12345")
    old = combine([a, b])
    decide(old, "claim", "same"), decide(old, "dataset", "different")
    new = combine([c, b, a])
    assert carry_over(old, new) == (2, 0)
    assert {(s["kind"], s["a"], s["b"]): s["decision"] for s in new["suggestions"] if s["decision"]} == {
        ("claim", "p2.C1", "p3.C1"): "same", ("dataset", "D2", "D3"): "different"}
    assert carry_over(old, combine([a, c]))[1] == 2


def test_what_cannot_be_combined():
    a, b = one("a", "x1", doi="10.1234/a"), one("b", "x2")
    with pytest.raises(GraphError, match="same paper"):
        combine([a, one("other", "x", doi="10.1234/A")])
    with pytest.raises(GraphError, match="already a combined"):
        combine([combine([a, b]), b])
    p = combine([a, b])
    p["suggestions"].append({"id": "S9", "kind": "dataset", "a": "D1", "b": "D2", "decision": "opposite"})
    with pytest.raises(GraphError, match="S9"):
        validate(p)


def test_the_inputs_are_not_changed():
    a, b = one("a", "GSE12345"), one("b", "GSE12345")
    before = json.dumps([a, b])
    combine([a, b])
    assert json.dumps([a, b]) == before


def test_scores_are_those_of_the_core_on_the_whole_graph():
    """The short cut for large graphs must not change a number."""
    import random

    from keystone import independent_support, keystones

    from keystone_paper.paper import KNOWN, POSSIBLE, build
    rnd = random.Random(3)
    for _ in range(5):
        def some(k, *names):
            return [rnd.choice(names) for _ in range(k)]
        p = combine([graph(n, [(f"C{i}", f"{n} says {i}", dict.fromkeys(some(3, "R0", "R1", "R2", "paper:a", "paper:b", f"C{(i + 1) % 4}")) ) for i in range(4)],
                           [(f"R{i}", f"{n} saw {i}", set(some(1, "D0", "D1")) if i else []) for i in range(3)],
                           [("D0", "GSE11111"), ("D1", f"GSE2222{n}")], [("a", "A", "10.1234/a", ["D0"]), ("b", f"B{n}", "", [])], doi=f"10.1234/{'abc'[n]}") for n in range(3)])
        got, g = score(validate(p)), build(p, flat=True)
        top = {c["id"]: c for c in got["claims"]}
        for i, r in top.items():
            assert r["high"] == independent_support(g, i, POSSIBLE).lines and r["data"] == independent_support(g, i, KNOWN).roots
        want = keystones(g, targets=[i for i in top if top[i]["high"]], candidates=[x["id"] for k in ("datasets", "papers", "results") for x in p[k]], policy=POSSIBLE, limit=8)
        assert [(k["node"], k["support_lost"], k["targets"]) for k in got["keystones"]] == [(k.node, k.support_lost, k.targets) for k in want]


def test_command_line(tmp_path, capsys):
    assert main(["demo", "--out", str(tmp_path / "d")]) == 0
    out = tmp_path / "d" / "combined"
    p = load(out / "paper-graph.json")
    assert "possible matches wait" in capsys.readouterr().out
    wet = next(s for s in p["suggestions"] if s["kind"] == "claim" and "wet" in next(c["quote"] for c in p["claims"] if c["id"] == s["b"]))
    wet["decision"] = "opposite"
    (out / "paper-graph.json").write_text(json.dumps(p))
    assert main(["score", str(out / "paper-graph.json"), "--db", str(tmp_path / "all.rl")]) == 0
    assert "Two papers say the opposite" in (out / "report.md").read_text("utf-8")
    graphs = [str(tmp_path / "d"), *map(str, sorted((folder() / "graphs").iterdir()))]
    assert main(["combine", *graphs, "--out", str(out)]) == 2  # does not overwrite decisions
    assert main(["combine", *graphs, "--out", str(out), "--update"]) == 0
    assert "Decisions kept: 1" in capsys.readouterr().err
    assert main(["combine", graphs[1], "--out", str(tmp_path / "x")]) == 1
    assert main(["combine", *graphs, "--out", graphs[0], "--update"]) == 1
