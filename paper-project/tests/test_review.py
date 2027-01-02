import json

import pytest

from keystone_paper.cli import main
from keystone_paper.combine import combine
from keystone_paper.llm import ModelError
from keystone_paper.paper import GraphError, validate
from keystone_paper.review import CHECK, THEMES, WRITE, bare, changes, draft, markdown
from test_combine import decide, graph


def paper(name, claim, data, number=12, **k):
    return graph(name, [("C1", claim, ["R1"])], [("R1", f"We saw {number}% in dry plots [7].", ["D1"])], [("D1", data)], title=f"Title {name}", **k)


ROOTS = "Deep roots protect barley yield under drought [3]."


@pytest.fixture
def joined():
    return validate(decide(combine([paper("a", ROOTS, "GSE11111"), paper("b", ROOTS, "GSE22222", 15)]), "claim", "same"))


class M:
    name, goes_to = "m", "nowhere"

    def __init__(self, *sentences, themes=None, holds=True):
        self.sentences, self.themes, self.holds, self.prompts = sentences, themes, holds, []

    def ask(self, system, prompt):
        self.prompts.append(prompt)
        if system == THEMES:
            return json.dumps({"themes": self.themes or [{"name": "Roots", "claims": ["p1.C1", "p9.C9"]}]})
        if system == WRITE:
            return json.dumps({"sentences": [{"text": t, "claims": c} for t, c in self.sentences]})
        assert system == CHECK
        if self.holds is None:
            raise ModelError("gone")
        return json.dumps({"checks": [{"id": f"s{i}", "holds": self.holds} for i in range(1, 30)]})


def kept(made):
    return [x["text"] for s in made["sections"] for x in s["sentences"]]


def test_only_sentences_that_their_claims_carry_are_kept(joined):
    good = "In dry plots the effect was 12 to 15%."
    made = draft(joined, model=M((good, ["p1.C1"]), ("It was 30%.", ["p1.C1"]), ("It was 7%.", ["p1.C1"]), ("It works.", []), ("It works.", ["p9.C9"]),
                                 ("It works [3].", ["p1.C1"]), ("Smith et al. showed it.", ["p1.C1"])))
    assert kept(made) == [good]
    assert [x["why"] for x in made["left_out"]] == ["the number 30% is not in its claims", "the number 7% is not in its claims", "names no claim",
                                                    "names claims it was not given: p9.C9", "names papers or adds its own citation", "names papers or adds its own citation"]
    text = markdown(joined, made)
    assert "In dry plots the effect was 12 to 15% [1, 2]." in text and "\u201cIt was 30%.\u201d" in text.split("### Left out")[1]


@pytest.mark.parametrize("holds", [False, None, "yes"])
def test_a_sentence_needs_a_clear_yes_from_the_second_check(joined, holds):
    made = draft(joined, model=M(("Deep roots help.", ["p1.C1"]), holds=holds))
    assert kept(made) == [] and "second check" in made["left_out"][0]["why"]


def test_no_claim_gets_lost_between_the_themes(joined):
    made = draft(joined, model=M(themes=[{"name": "| Bad\n# name", "claims": ["p9.C9"]}, "x"]))
    assert [(s["name"], s["claims"]) for s in made["sections"]] == [("Other findings", ["p1.C1"])]


def test_both_sides_of_a_disagreement_are_in_one_section():
    p = validate(decide(combine([paper("a", ROOTS, "GSE11111"), paper("b", ROOTS.replace("protect", "do not protect"), "GSE11111")]), "claim", "opposite"))
    m = M(themes=[{"name": "A", "claims": ["p1.C1"]}, {"name": "B", "claims": ["p2.C1"]}])
    made = draft(p, model=m)
    assert [s["claims"] for s in made["sections"]] == [["p1.C1", "p2.C1"]] and "opposite of: p2.C1" in m.prompts[1]
    text = markdown(p, made)
    assert "**Where papers disagree**" in text and "Both use GSE11111" in text


def test_without_a_model_there_are_tables_and_no_sentences(joined):
    made = draft(joined)
    text = markdown(joined, made)
    assert kept(made) == [] and "| Deep roots protect barley yield under drought. [1, 2] | 2 | 2 | p1.C1 |" in text
    assert "**Best supported**" in text and "1. Title a\n2. Title b" in text and "were written by a model" not in text


def test_a_claim_taken_from_elsewhere_cites_the_original():
    second = graph("b", [("C1", "Roots matter a lot.", ["paper:x"])], papers=[("x", "Lee K. Soil. 2001", "10.1234/lee", [])])
    p = validate(combine([paper("a", ROOTS, "GSE11111", doi="10.1234/a"), second, graph("c", [("C1", "Plants have roots.", ["paper:y"])], papers=[("y", "A", "10.1234/a", [])])]))
    refs = markdown(p, draft(p)).split("## References")[1].split("## How")[0]
    assert "Lee K. Soil. 2001. *Not read here: cited in p2.*" in refs and "Title b" not in refs and "Title c" not in refs and refs.count("10.1234/a") == 1


def test_what_to_look_at_again(joined):
    made = json.loads(json.dumps(draft(joined, model=M(("Deep roots help.", ["p1.C1"])))))
    assert changes(joined, made) == []
    a, b = paper("a", ROOTS, "GSE11111"), paper("b", ROOTS, "GSE11111", 15)
    c = paper("c", ROOTS.replace("protect", "do not protect"), "GSE33333")
    worse = validate(decide(combine([c, a, b]), "claim", "same"))  # b turns out to use the data of a
    for s in worse["suggestions"]:
        if "p1.C1" in (s["a"], s["b"]):
            s["decision"] = "opposite"
    got = changes(worse, made)
    assert [(x["text"], x["why"]) for x in got] == [("Deep roots help.", "another paper now says the opposite"), ("Deep roots do not protect barley yield under drought.", "new claim (p1)")]
    for s in worse["suggestions"]:
        if s["decision"] == "opposite":
            s["decision"] = "different"
    assert changes(worse, made)[0]["why"] == "independent sources were 2, now 1"
    assert "no longer in the graph" in changes(validate(combine([c, graph("d", [("C1", "Milk.", [])])])), made)[0]["why"]


def test_what_cannot_be_reviewed():
    with pytest.raises(GraphError, match="joined graph"):
        draft(paper("a", ROOTS, "x1"))
    with pytest.raises(GraphError, match="nothing to review"):
        draft(validate(combine([graph("a", [("C1", "One.", [])]), graph("b", [("C1", "Two.", [])])])))


def test_marks_of_the_original_paper_are_removed():
    assert bare("Roots matter [1, 3\u20135], yes [@a; @b].") == "Roots matter, yes." and bare("A [wild] type") == "A [wild] type"


def test_command_line(tmp_path, capsys):
    assert main(["demo", "--out", str(tmp_path)]) == 0
    text = (tmp_path / "combined" / "review.md").read_text("utf-8")
    assert "### Left out (2)" in text and "25% in all cereals" not in text.split("### Left out")[0]
    graphs = str(tmp_path / "combined")
    assert main(["review", graphs, "--title", "Roots"]) == 0
    assert main(["review", graphs]) == 2  # does not replace somebody's text
    assert main(["review", graphs, "--check", str(tmp_path / "combined" / "review" / "review.json")]) == 0
    assert "Nothing in the review needs another look" in capsys.readouterr().out
    assert main(["review", str(tmp_path)]) == 1


def test_a_second_model_can_do_the_check(joined, tmp_path, monkeypatch):
    writer, checker = M(("Deep roots help.", ["p1.C1"])), M(holds=False)
    checker.name = "other"
    made = draft(joined, model=writer, checker=checker)
    assert kept(made) == [] and len(checker.prompts) == 1 and len(writer.prompts) == 2
    assert "checked by other." in markdown(joined, made) and "which can miss its own mistakes" in markdown(joined, draft(joined, model=writer))
    (tmp_path / "g.json").write_text(json.dumps(joined))
    asked = []
    monkeypatch.setattr("keystone_paper.cli.choose", lambda *a: asked.append(a) or (writer if len(asked) % 2 else checker))

    def go(*x):
        asked.clear()
        return main(["review", str(tmp_path / "g.json"), "--out", str(tmp_path / "r"), "--force", *x]), asked[1:]
    assert go("--llm", "openai", "--model", "a", "--base-url", "http://x/v1", "--check-model", "b") == (0, [("openai", "b", "http://x/v1")])
    assert go("--llm", "openai", "--model", "a", "--base-url", "http://x/v1", "--check-llm", "claude") == (0, [("claude", None, None)])
    assert go("--check-model", "b")[0] == 1
