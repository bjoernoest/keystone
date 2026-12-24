"""Source anchors (FR-M4, FR-M9, FR-M10): only an edit to the anchored part makes a fact stale."""
import json

import pytest

from plumbline import PlumblineError, anchors
from plumbline import sources as src

CODE = '''"""Module."""
import time

MAX_AGE = 60


class Session:
    """A session."""

    ttl = 8

    def refresh(self, now):
        """Refresh it."""
        return now + self.ttl  # hours


def other():
    return 1
'''


# ------------------------------------------------------------------ matching
@pytest.mark.parametrize("quote,text,holds", [
    ("open source software", "It is open\n  source   software.", True),
    ("open source", "It is source available", False),
    ("costs 10", "costs 100", False),
    ("costs 10", "costs 10.5", False),
    ("costs 10", "it costs 10.", True),
    ("10 users", "110 users", False),
    ("5 users", "1.5 users", False),
    ("cat", "concatenate", False),
    ("Caf\u00e9", "Cafe\u0301", True),
    ("f(x)", "y = f(x)+1", True),
])
def test_quotes_match_words_exactly(quote, text, holds):
    assert anchors.holds_quote(anchors.clean(quote), anchors.clean(text)) is holds


@pytest.mark.parametrize("old,new,holds", [
    ("# hours", "# in hours", True),
    ("now + self.ttl", "(now   +   self.ttl)", True),
    ('"""Refresh it."""', '"""Something else."""', True),
    ("return 1", "return 2", True),
    ("now + self.ttl", "now - self.ttl", False),
    ("def refresh", "def renew", False),
    ("class Session:", "class Session(:", False),
])
def test_symbol_follows_the_syntax_tree(old, new, holds):
    a = anchors.create("symbol", "Session.refresh", CODE)
    assert anchors.compare(a, CODE.replace(old, new))[0] is holds


def test_symbols_can_be_constants_classes_and_nested_in_blocks():
    assert anchors.symbol_code("MAX_AGE", CODE) == "MAX_AGE = 60"
    assert anchors.symbol_code("Session.ttl", CODE) == "ttl = 8"
    text = "try:\n    import x\n    A = 1\nexcept ImportError:\n    A = 2\n"
    assert anchors.symbol_code("A", text) == "A = 1\nA = 2"
    assert anchors.symbol_code("nope", CODE) is None and anchors.symbol_code("Session.nope", CODE) is None


def test_nearest_passage_is_shown_for_a_lost_quote():
    a = anchors.create("quote", "DBX is released under the Apache license", "x DBX is released under the Apache license y")
    ok, now = anchors.compare(a, "x DBX is released under the Business license y")
    assert not ok and "Business license" in now


# ------------------------------------------------------------------ in the store
def test_edit_elsewhere_keeps_the_fact_and_edit_of_the_quote_does_not(rx, write):
    write("lic.md", "Intro.\n\nDBX is open source.\n\nSupport costs 10.")
    lic = rx.remember("DBX is OSS", [rx.file("lic.md", quote="DBX is open source")])
    price = rx.remember("Support is 10", [rx.file("lic.md", quote="Support costs 10")])
    whole = rx.remember("The licence page is short", [rx.file("lic.md")])
    a = rx.assume("stays OSS", [lic])
    write("lic.md", "New intro!\n\nSupport costs 12.\n\nDBX is   open\nsource.")
    rep = rx.check()
    assert rep["stale"] == [price, whole] and rep["kept"] == [lic]
    assert rx.get(lic)["status"] == "valid" and rx.get(a)["status"] == "unverified"
    change = next(h for h in rx.why(price)["history"] if h["to"] == "stale")
    assert change["excerpt_from"] == "Support costs 10" and "12" in change["excerpt_to"]
    assert rx.check() == {"changed_sources": [], "stale": [], "at_risk": []}
    write("lic.md", "DBX is source available.")
    assert set(rx.check()["stale"]) == {lic, a}


def test_symbol_anchor_in_the_store(rx, write):
    write("s.py", CODE)
    f = rx.remember("Sessions add the ttl", [rx.file("s.py", symbol="Session.refresh")])
    write("s.py", CODE.replace("return 1", "return 2").replace("# hours", "# h"))
    assert rx.check()["kept"] == [f]
    write("s.py", CODE.replace("now + self.ttl", "now * self.ttl"))
    assert rx.check()["stale"] == [f]
    rx.verify(f, True)                                               # now rests on the new code
    write("s.py", CODE.replace("now + self.ttl", "now * self.ttl") + "\nx = 1\n")
    assert rx.check()["kept"] == [f]
    assert {"rests_on": [{"symbol": "Session.refresh"}]}.items() <= rx.why(f)["edges"][0].items()


def test_verified_fact_whose_quote_is_gone_rests_on_the_whole_file_until_requoted(rx, write):
    write("a.md", "The team uses JWT tokens.")
    f = rx.remember("auth is JWT", [rx.file("a.md", quote="uses JWT tokens")])
    write("a.md", "The team relies on JWT tokens.")
    assert rx.check()["stale"] == [f]
    rx.verify(f, True)
    assert "rests_on" not in rx.why(f)["edges"][0]
    write("a.md", "The team relies on JWT tokens. More.")
    assert rx.check()["stale"] == [f]
    rx.verify(f, True)
    assert rx.remember("auth is JWT", [rx.file("a.md", quote="relies on JWT tokens")]) == f
    write("a.md", "The team relies on JWT tokens. Even more.")
    assert rx.check()["kept"] == [f]


def test_wrong_anchor_is_refused_and_leaves_nothing_behind(rx, write):
    write("a.md", "The sky is blue.")
    write("a.py", "x = 1\n")
    for spec in (rx.file("a.md", quote="The sky is green"), rx.file("a.py", symbol="y"), rx.file("no.md", quote="x")):
        with pytest.raises(PlumblineError):
            rx.remember("claim", [spec])
    assert rx.store.q("MATCH (f:Fact) RETURN f.id AS id") == []
    with pytest.raises(ValueError):
        rx.file("a.md", symbol="x")
    with pytest.raises(ValueError):
        rx.file("a.py", quote="x", symbol="x")


def test_two_quotes_from_one_file_both_count(rx, write):
    write("a.md", "One is red. Two is blue. Three is odd.")
    f = rx.remember("colours", [rx.file("a.md", quote="One is red"), rx.file("a.md", quote="Two is blue")])
    write("a.md", "One is red. Two is blue. Three is even.")
    assert rx.check()["kept"] == [f]
    write("a.md", "One is red. Two is green. Three is even.")
    assert rx.check()["stale"] == [f]


def test_deleted_file_makes_anchored_facts_stale(rx, write, tmp_path):
    write("a.md", "One is red.")
    f = rx.remember("x", [rx.file("a.md", quote="One is red")])
    (tmp_path / "a.md").unlink()
    assert rx.check()["stale"] == [f]


def test_quote_from_a_page_that_was_unreachable_is_checked_at_the_first_fetch(rx, monkeypatch):
    pages = {}

    def fetch(address, timeout=10.0):
        src._last_page.clear()
        if address not in pages:
            return None
        src._last_page[address] = pages[address]
        return src.digest(pages[address])

    monkeypatch.setattr(src, "hash_url", fetch)
    good = rx.remember("a", [rx.url("https://a.com", quote="price is 10")])
    bad = rx.remember("b", [rx.url("https://b.com", quote="price is 10")])
    assert len(rx.check()["unreachable"]) == 2
    pages.update({"https://a.com": "the price is 10 now", "https://b.com": "the price is 12 now"})
    assert rx.check()["stale"] == [bad]
    pages["https://a.com"] = "today the price is 10"
    assert rx.check()["kept"] == [good]


def test_next_step_shows_what_changed(rx, write):
    write("a.md", "The limit is 5 users per team.")
    f = rx.remember("limit 5", [rx.file("a.md", quote="The limit is 5 users per team")])
    write("a.md", "The limit is 9 users per team.")
    rx.check()
    step = rx.next_step("a")
    assert step["id"] == f and "5 users" in step["context"]["changed_text"]["was"]
    assert "9 users" in step["context"]["changed_text"]["now"]


def test_cli_quote(tmp_path, capsys):
    from plumbline.cli import main

    (tmp_path / "a.md").write_text("One is red. Two is blue.")
    base = ["--store", str(tmp_path / "s.rl"), "--root", str(tmp_path), "--json"]
    assert main([*base, "remember", "red", "--from", "a.md", "--quote", "One is red"]) == 0
    fid = json.loads(capsys.readouterr().out)["id"]
    assert main([*base, "remember", "x", "--from", "a.md", "--from", "b.md", "--quote", "One"]) != 0
    capsys.readouterr()
    (tmp_path / "a.md").write_text("One is red. Two is green.")
    main([*base, "check"])
    assert json.loads(capsys.readouterr().out)["kept"] == [fid]
