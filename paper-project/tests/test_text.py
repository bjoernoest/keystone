import pytest

from keystone_paper.text import citations, find_quote, labels, numbers, plain_ref, sentences

REFS = {r.id: r for r in [plain_ref("[1] Smith J. Roots. (2020)", 1), plain_ref("[2] van der Berg T. Soil. (2019a)", 2),
                          plain_ref("[3] Lee K. Yield. (2018) doi:10.5555/ABC.1.", 3)]}


@pytest.mark.parametrize("quote, found", [
    ("yield rose by 14.2%", True), ("yield rose by 14", False), ("yield rose by 1", False), ("ield rose", False),
    ("the \u201cbest\u201d  lines", True), ("yield fell by 14.2%", False), ("", False)])
def test_a_quote_must_be_word_for_word(quote, found):
    assert bool(find_quote(quote, 'In the "best" lines yield rose by 14.2% \u2013 twice.')) is found


def test_citation_styles():
    def refs(text):
        return [(c.refs, c.missing) for c in citations(text, REFS)]
    assert refs("as shown [1-3].") == [(["ref1", "ref2", "ref3"], [])]
    assert refs("as shown [1, 9].") == [(["ref1"], ["9"])]
    assert refs("(95% CI [1, 3])") == []
    assert refs("known (Smith et al., 2020; van der Berg, 2019a)") == [(["ref1", "ref2"], [])]
    assert refs("Lee and Roe (2018) saw it") == [(["ref3"], [])]
    assert refs("new (Nobody et al., 2001)") == [([], ["Nobody 2001"])]
    assert refs("in spring (May 2020)") == []
    assert REFS["ref3"].doi == "10.5555/abc.1"


def test_labels():
    assert labels("see Fig. 2a, 3 and Tables S1-S2") == ["Figure 2", "Figure 3", "Table S1", "Table S2"]
    assert labels("Figures 2-4") == ["Figure 2", "Figure 3", "Figure 4"]


def test_sentences_keep_abbreviations_together():
    t = "Smith et al. found it (Fig. 2). Yield rose.[3] B. distachyon did not."
    assert [t[a:b] for a, b in sentences(t)] == ["Smith et al. found it (Fig. 2).", "Yield rose.[3]", "B. distachyon did not."]


def test_numbers():
    assert [n.raw for n in numbers("In 2020, B73 had 1,200 plants, 14.2% more; see Figure 3.")] == ["1,200", "14.2%"]

    def agree(a, b):
        return numbers(a)[0].agrees(numbers(b)[0])
    assert agree("14%", "14.2%") and agree("18%", "0.18") and agree("twelve", "12") and agree("0.18", "18%")
    assert not agree("18%", "14.2%") and not agree("14.2%", "14%") and not agree("15%", "14.2%")
