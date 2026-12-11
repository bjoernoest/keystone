"""Memory layer: FR-M1 to FR-M7, sources and hashing edge cases."""
import pytest

from plumbline import Plumbline, PlumblineError
from plumbline import sources as src


def changes_on(rx, node_id):
    return rx.store.q("MATCH (c:Change)-[:ON]->(:R {id: $id}) RETURN c.from AS f, c.to AS t, c.event AS e "
                      "ORDER BY c.seq", id=node_id)


# --- FR-M1 / FR-M2 ---------------------------------------------------------
def test_remember_links_file_source_with_hash(rx, write):
    write("auth.py", "AUTH = 'jwt'")
    f = rx.remember("Auth uses JWT", [rx.file("auth.py")])
    node = rx.get(f)
    assert node["status"] == "valid"
    s = rx.store.q("MATCH (:Fact {id: $f})-[:FROM]->(s:Source) RETURN s {.*} AS s", f=f)[0]["s"]
    assert s["kind"] == "file" and s["ref"] == "auth.py"
    assert s["hash"] == src.digest("AUTH = 'jwt'") and s["checked_at"] is not None


def test_user_source_has_no_hash_and_is_unverified(rx):
    f = rx.remember("Prefers tabs", [rx.user("I prefer tabs")])
    assert rx.get(f)["status"] == "unverified"
    s = rx.store.q("MATCH (:Fact {id: $f})-[:FROM]->(s:Source) RETURN s.hash AS h, s.kind AS k", f=f)[0]
    assert s == {"h": None, "k": "user"}


def test_memory_source_creates_derived_from(rx, write):
    write("a.txt", "x")
    f1 = rx.remember("base", [rx.file("a.txt")])
    f2 = rx.remember("derived", [f1])
    assert rx.store.q("MATCH (:Fact {id: $a})-[:DERIVED_FROM]->(:Fact {id: $b}) RETURN count(*) AS c",
                      a=f2, b=f1)[0]["c"] == 1


def test_sources_are_shared(rx, write):
    write("a.txt", "x")
    rx.remember("one", [rx.file("a.txt")])
    rx.remember("two", [rx.file("a.txt")])
    assert rx.store.q("MATCH (s:Source) RETURN count(s) AS c")[0]["c"] == 1


def test_unknown_derived_id_rejected(rx):
    with pytest.raises(PlumblineError):
        rx.remember("x", ["f-999"])


# --- hashing edge cases ----------------------------------------------------
def test_whitespace_and_line_endings_do_not_change_hash():
    assert src.digest("a b\nc") == src.digest("a  b\r\n c\n\n")
    assert src.digest("a b c") != src.digest("a b d")


def test_deleted_file_counts_as_changed(rx, write, tmp_path):
    write("a.txt", "x")
    f = rx.remember("fact", [rx.file("a.txt")])
    (tmp_path / "a.txt").unlink()
    rep = rx.check()
    assert rep["stale"] == [f]
    assert rx.store.q("MATCH (s:Source) RETURN s.hash AS h")[0]["h"] == src.MISSING


# --- FR-M3 recall ----------------------------------------------------------
def test_recall_returns_status_provenance_and_warns_when_stale(rx, write):
    write("auth.py", "jwt")
    f = rx.remember("Auth uses JWT tokens", [rx.file("auth.py")])
    rx.remember("Billing uses Stripe", [rx.user("told me")])
    hits = rx.recall("JWT")
    assert [h["id"] for h in hits] == [f]
    assert hits[0]["sources"][0]["ref"] == "auth.py" and "warning" not in hits[0]
    write("auth.py", "session cookies")
    rx.check()
    hit = rx.recall("JWT")[0]
    assert hit["status"] == "stale" and hit["warning"].startswith("STALE")


def test_recall_ignores_query_syntax(rx):
    rx.remember("C++ is fast", [rx.user("x")])
    assert rx.recall("C++ (fast)!")[0]["text"] == "C++ is fast"
    assert rx.recall("!!!") == []


# --- FR-M4 check -----------------------------------------------------------
def test_check_marks_stale_and_spreads(rx, write):
    write("a.txt", "v1")
    f1 = rx.remember("base", [rx.file("a.txt")])
    f2 = rx.remember("derived", [f1])
    f3 = rx.remember("derived2", [f2])
    rep = rx.check()
    assert rep == {"changed_sources": [], "stale": [], "at_risk": []}
    write("a.txt", "v2")
    rep = rx.check()
    assert rep["stale"] == [f1, f2, f3]
    assert rx.get(f1)["stale_from"] == "source" and rx.get(f3)["stale_from"] == "upstream"


def test_check_twice_is_idempotent(rx, write):
    write("a.txt", "v1")
    f = rx.remember("base", [rx.file("a.txt")])
    rx.assume("x", [f])
    write("a.txt", "v2")
    rx.check()
    fp = rx.store.fingerprint()
    assert rx.check() == {"changed_sources": [], "stale": [], "at_risk": []}
    assert rx.store.fingerprint() == fp


# --- FR-M5 verify ----------------------------------------------------------
def test_verify_true_restores_upstream_stale_nodes(rx, write):
    write("a.txt", "v1")
    f1 = rx.remember("base", [rx.file("a.txt")])
    f2 = rx.remember("derived", [f1])
    write("a.txt", "v2")
    rx.check()
    res = rx.verify(f1, True)
    assert res["cleared"] == [f2]
    assert rx.get(f1)["status"] == "valid"
    assert rx.get(f2)["status"] == "unverified"  # restored to its previous status


def test_verify_false_on_fact_contradicts_and_spreads(rx, write):
    write("a.txt", "v1")
    f1 = rx.remember("base", [rx.file("a.txt")])
    f2 = rx.remember("derived", [f1])
    res = rx.verify(f1, False)
    assert res["status"] == "contradicted" and res["stale"] == [f2]


def test_verify_rejects_non_beliefs(rx, write):
    a = rx.assume("x")
    d = rx.decide("y", [a])
    with pytest.raises(PlumblineError):
        rx.verify(d, True)


# --- FR-M6 why / FR-M7 change log -----------------------------------------
def test_why_returns_chain_and_history(rx, write):
    write("a.txt", "v1")
    f = rx.remember("base", [rx.file("a.txt")])
    a = rx.assume("assumption", [f])
    d = rx.decide("decision", [a])
    t = rx.add_task("task", d)
    write("a.txt", "v2")
    rx.check()
    w = rx.why(t)
    ids = {n["id"] for n in w["chain"]}
    assert {t, d, a, f} <= ids and any(n["label"] == "Source" for n in w["chain"])
    assert {"from": f, "type": "FROM", "to": w["chain"][-1]["id"]} in w["edges"] or \
        any(e["type"] == "FROM" for e in w["edges"])
    assert w["history"][0]["seq"] > w["history"][-1]["seq"]  # newest first
    assert {h["node"] for h in w["history"]} >= {f, a, d, t}


def test_every_status_change_writes_a_change_node(rx, write, clock):
    write("a.txt", "v1")
    f = rx.remember("base", [rx.file("a.txt")])
    write("a.txt", "v2")
    rx.check()
    rx.verify(f, True)
    assert [(c["f"], c["t"], c["e"]) for c in changes_on(rx, f)] == [
        ("valid", "stale", "source_changed"), ("stale", "valid", "verified")]
    cause = rx.store.q("MATCH (c:Change {event:'source_changed'})-[:ON]->(:Fact {id: $f}) "
                       "MATCH (c)-[:CAUSED_BY]->(s:Source) RETURN s.ref AS r", f=f)
    assert cause == [{"r": "a.txt"}]


# --- NFR-1 persistence -----------------------------------------------------
def test_store_survives_reopen(tmp_path, clock, write):
    write("a.txt", "v1")
    path = str(tmp_path / "p.rl")
    r = Plumbline(path, root=tmp_path, clock=clock)
    f = r.remember("base", [r.file("a.txt")])
    r.assume("a", [f])
    fp = r.store.fingerprint()
    r.close()
    r2 = Plumbline(path, root=tmp_path, clock=clock)
    assert r2.store.fingerprint() == fp
    assert r2.remember("next", []) == "f-4"  # id counter persisted too
    r2.close()


def test_ids_are_deterministic(tmp_path, clock):
    def run(p):
        r = Plumbline(str(p), root=tmp_path, clock=clock)
        f = r.remember("x", [r.user("u")])
        a = r.assume("y", [f])
        fp = r.store.fingerprint()
        r.close()
        return (f, a, fp)
    assert run(tmp_path / "1.rl") == run(tmp_path / "2.rl")


def test_remember_after_editing_the_source_keeps_the_new_fact_current(rx, write):
    write("a.md", "v1")
    old = rx.remember("A is v1", [rx.file("a.md")])
    write("a.md", "v2")
    new = rx.remember("A is v2", [rx.file("a.md")])              # remembered before any check
    assert rx.get(old)["status"] == "stale"                       # the old content is the stale one
    assert rx.get(new)["status"] == "valid"
    rep = rx.check()                                              # and the next check agrees
    assert rep["changed_sources"] == [] and rx.get(new)["status"] == "valid"


def test_code_sources_keep_indentation_significant():
    v1 = "def f():\n    if x:\n        return 1\n"
    v2 = "def f():\n    if x:\n            return 1\n"
    assert src.digest(v1, line_based=True) != src.digest(v2, line_based=True)
    assert src.digest("a b\r\nc  \n", line_based=True) == src.digest("a b\nc\n", line_based=True)
    assert src.digest("a  b", line_based=True) != src.digest("a b", line_based=True)  # spacing kept
    assert src.structured("auth.py") and src.structured("conf/app.yaml")
    assert not src.structured("README.md") and not src.structured("LICENSE")


def test_code_source_indentation_change_is_detected(rx, write):
    write("auth.py", "def f():\n    if x:\n        return 1\n")
    f = rx.remember("f returns 1", [rx.file("auth.py")])
    write("auth.py", "def f():\n    if x:\n            return 1\n")
    assert rx.check()["stale"] == [f]


def test_prose_source_rewrapping_is_still_not_a_change(rx, write):
    write("README.md", "alpha\nbeta\n")
    f = rx.remember("docs say alpha beta", [rx.file("README.md")])
    write("README.md", "alpha  beta")
    assert rx.check()["changed_sources"] == []
    assert rx.get(f)["status"] == "valid"
