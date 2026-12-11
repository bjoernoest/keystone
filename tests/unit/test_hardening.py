"""URL sources that fail or lie, duplicate facts, fact editing, forgetting, author, recalling notes."""
import http.server
import threading

import pytest

from plumbline import Plumbline, PlumblineError
from plumbline import sources as src


class Page:
    """A local web server whose page can change or go away."""

    def __init__(self):
        self.body = b"<p>price is 10</p>"
        page = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(page.body)

            def log_message(self, *a):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}/p"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def page():
    p = Page()
    yield p
    try:
        p.stop()
    except Exception:
        pass


# ------------------------------------------------------------------ URL sources
def test_unreachable_url_is_unknown_not_changed(rx, page):
    f = rx.remember("price is 10", [rx.url(page.url)])
    page.stop()
    rep = rx.check()
    assert rep["changed_sources"] == [] and rep["stale"] == [] and len(rep["unreachable"]) == 1
    assert rx.get(f)["status"] == "valid"


def test_url_back_with_same_content_stays_valid_and_real_change_still_detected(rx, page):
    f = rx.remember("price is 10", [rx.url(page.url)])
    assert rx.check()["changed_sources"] == []
    page.body = b"<p>price is 12</p>"
    assert rx.check()["stale"] == [f]


def test_url_first_fetch_failed_then_succeeds_is_a_baseline(rx, page, monkeypatch):
    real = src.hash_url
    monkeypatch.setattr(src, "hash_url", lambda a, timeout=10.0: None)
    f = rx.remember("price is 10", [rx.url(page.url)])
    assert rx.check()["unreachable"]
    monkeypatch.setattr(src, "hash_url", real)
    rep = rx.check()
    assert rep["changed_sources"] == [] and rx.get(f)["status"] == "valid"
    page.body = b"<p>price is 12</p>"
    assert rx.check()["stale"] == [f]


@pytest.mark.parametrize("bad", ["file:///etc/passwd", "ftp://example.com/x", "gopher://x", "/etc/passwd", ""])
def test_only_http_urls_are_sources(rx, bad):
    with pytest.raises(ValueError):
        rx.remember("x", [rx.url(bad)])
    assert src.hash_url(bad) is None


def test_url_reads_a_capped_amount(page, monkeypatch):
    monkeypatch.setattr(src, "MAX_URL_BYTES", 20)
    page.body = b"a" * 20 + b"one"
    first = src.hash_url(page.url)
    page.body = b"a" * 20 + b"two"
    assert src.hash_url(page.url) == first


# ------------------------------------------------------------------ dedupe, author, retitle
def test_same_fact_from_same_sources_is_not_duplicated(rx, write):
    write("a.md", "x")
    a = rx.remember("A is red", [rx.file("a.md")])
    assert rx.remember("A is red", [rx.file("a.md")]) == a
    assert rx.remember("A is red", [rx.file("a.md"), rx.user("said so")]) != a      # other sources
    assert rx.remember("A is blue", [rx.file("a.md")]) != a                          # other text
    assert len(rx.recall("red")) == 2        # the original and the one with an extra source


def test_remember_after_stale_makes_a_fresh_fact(rx, write):
    write("a.md", "x")
    a = rx.remember("A is red", [rx.file("a.md")])
    write("a.md", "y")
    rx.check()
    assert rx.get(a)["status"] == "stale"
    assert rx.remember("A is red", [rx.file("a.md")]) != a


def test_author_is_recorded(rx):
    f = rx.remember("by someone", [rx.user("u")], agent="alice")
    g = rx.remember("by nobody", [rx.user("u")])
    by = {h["id"]: h.get("by") for h in rx.recall("by")}
    assert by == {f: "alice", g: None}


def test_retitle_fixes_a_fact_typo_and_search_follows(rx):
    f = rx.remember("DBX is Apche-2.0", [rx.user("docs")])
    rx.retitle(f, "DBX is Apache-2.0")
    assert rx.get(f)["text"] == "DBX is Apache-2.0"
    assert [h["id"] for h in rx.recall("Apache")] == [f]
    assert rx.why(f)["history"][0]["event"] == "retitled"


# ------------------------------------------------------------------ forget
def test_forget_erases_text_and_flags_dependents(rx, write):
    write("a.md", "x")
    base = rx.remember("API key is hunter2", [rx.file("a.md")])
    other = rx.remember("another fact", [rx.file("a.md")])
    a = rx.assume("we can log in", [base])
    d = rx.decide("log in", [a])
    t = rx.add_task("do the login", d)
    rx.note("alice", base, "saw it in a.md: hunter2")
    out = rx.forget(base)
    assert out["forgotten"] and a in out["stale"] and d in out["at_risk"]
    with pytest.raises(PlumblineError):
        rx.get(base)
    assert rx.get(a)["status"] == "stale" and rx.get(d)["status"] == "at_risk" and rx.get(t)["at_risk"]
    assert rx.get(other)["status"] == "valid"
    dump = str(rx.store.export())
    assert "hunter2" not in dump and base not in str(rx.recall("hunter2"))
    assert rx.recall("hunter2") == [] and rx.recall("hunter2", kinds=["Note"]) == []


def test_forget_removes_user_statement_but_keeps_shared_sources(rx, write):
    write("a.md", "x")
    s1 = rx.remember("one", [rx.user("my password is swordfish")])
    rx.remember("two", [rx.file("a.md")])
    rx.remember("three", [rx.file("a.md")])
    rx.forget(s1)
    assert "swordfish" not in str(rx.store.export())
    rx.forget(rx.recall("two")[0]["id"])
    assert rx.check()["changed_sources"] == []      # the shared file source is still there
    write("a.md", "y")
    assert len(rx.check()["stale"]) == 1


def test_forget_only_facts_and_notes(rx):
    a = rx.assume("an assumption")
    with pytest.raises(PlumblineError):
        rx.forget(a)
    with pytest.raises(PlumblineError):
        rx.forget("f-999")


def test_forget_a_note(rx):
    f = rx.remember("fact", [rx.user("u")])
    n = rx.note("alice", f, "secret note")["id"]
    rx.forget(n)
    assert rx.recall("secret", kinds=["Note"]) == [] and rx.get(f)["status"] == "unverified"


# ------------------------------------------------------------------ recall kinds
def test_recall_finds_notes_and_tasks_only_when_asked(rx):
    f = rx.remember("DBX license", [rx.user("u")])
    a = rx.assume("DBX stays open", [f])
    d = rx.decide("Recommend DBX", [a])
    t = rx.add_task("Write DBX deployment config", d)
    n = rx.note("bob", f, "the DBX license page moved to /legal")["id"]
    assert [h["id"] for h in rx.recall("DBX", limit=10)] == sorted(
        [h["id"] for h in rx.recall("DBX", limit=10)])   # default call still works
    default = {h["kind"] for h in rx.recall("DBX", limit=10)}
    assert default <= {"Fact", "Assumption", "Decision"}
    hits = rx.recall("deployment", kinds=["Task"])
    assert [h["id"] for h in hits] == [t] and hits[0]["rests_on"][0]["id"] == d
    [note] = rx.recall("legal", kinds=["Note"])
    assert note["id"] == n and note["by"] == "bob" and note["about"] == f and note["kind"] == "Note"
