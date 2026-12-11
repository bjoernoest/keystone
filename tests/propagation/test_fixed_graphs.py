"""Propagation on hand-built graphs with known answers (FR-M4, FR-M5, FR-C1 to C3)."""
import pytest

from plumbline import PlumblineError
from tests.conftest import force_done


def build_license(rx, write):
    """The demo shape in miniature: two vendors, one recommendation, tasks on both branches."""
    write("dbx.md", "Apache-2.0")
    write("graphly.md", "MIT")
    f1 = rx.remember("DBX is Apache-2.0", [rx.file("dbx.md")])
    f2 = rx.remember("Graphly is MIT", [rx.file("graphly.md")])
    a1 = rx.assume("DBX stays open source", [f1])
    a2 = rx.assume("Graphly stays open source", [f2])
    d_eval = rx.decide("DBX passes license review", [a1])
    d_rec = rx.decide("Recommend DBX", [d_eval])
    d_other = rx.decide("Graphly is the fallback", [a2])
    t_cfg = rx.add_task("DBX config", d_rec)
    t_mig = rx.add_task("DBX migration", d_rec, depends_on=[t_cfg])
    t_doc = rx.add_task("DBX docs", d_rec)
    t_fb = rx.add_task("Graphly notes", d_other)
    return locals()


def test_chain_contradiction_reopens_done_and_claimed_only(rx, write):
    g = build_license(rx, write)
    force_done(rx, g["t_cfg"], g["t_fb"])
    rx.claim("w", g["t_mig"])  # deps done -> claimable
    res = rx.contradict(g["f1"], g["a1"])
    assert res["invalidated"] == [g["d_eval"], g["d_rec"]]
    assert sorted(res["reopened"]) == sorted([g["t_cfg"], g["t_mig"]])
    assert res["untouched_open"] == [g["t_doc"]]
    assert rx.get(g["t_doc"])["status"] == "open"           # open stays open
    assert rx.get(g["t_fb"])["status"] == "done"            # sibling branch untouched
    assert rx.get(g["d_other"])["status"] == "valid"
    assert rx.store.q("MATCH ()-[c:CLAIMED]->(:Task {id: $t}) RETURN count(c) AS n", t=g["t_mig"])[0]["n"] == 0


def test_source_change_never_reopens(rx, write):
    g = build_license(rx, write)
    force_done(rx, g["t_cfg"])
    write("dbx.md", "BSL")
    rep = rx.check()
    assert rep["stale"] == [g["f1"], g["a1"]]
    assert set(rep["at_risk"]) == {g["d_eval"], g["d_rec"], g["t_cfg"], g["t_mig"], g["t_doc"]}
    assert rx.get(g["t_cfg"])["status"] == "done"
    assert rx.get(g["d_other"])["status"] == "valid"


def test_stale_then_reconfirmed_clears_everything(rx, write):
    g = build_license(rx, write)
    force_done(rx, g["t_cfg"])
    write("dbx.md", "Apache-2.0, typo fixed")
    rx.check()
    rx.verify(g["f1"], True)
    assert rx.get(g["a1"])["status"] == "unverified"   # back to what it was
    for d in ("d_eval", "d_rec"):
        assert rx.get(g[d])["status"] == "valid"
    for t in ("t_cfg", "t_mig", "t_doc"):
        assert rx.get(g[t])["at_risk"] is False
    assert rx.get(g["t_cfg"])["status"] == "done"


def test_stale_then_contradicted(rx, write):
    g = build_license(rx, write)
    force_done(rx, g["t_cfg"], g["t_doc"])
    write("dbx.md", "BSL")
    rx.check()
    rx.verify(g["f1"], True)  # the fact text is re-read; still "a license file exists"
    res = rx.verify(g["a1"], False)
    assert sorted(res["reopened"]) == sorted([g["t_cfg"], g["t_doc"]])
    assert res["invalidated"] == [g["d_eval"], g["d_rec"]]


def test_diamond_changes_each_node_once(rx, write):
    write("s.md", "v1")
    f = rx.remember("f", [rx.file("s.md")])
    a = rx.assume("a", [f])
    d1 = rx.decide("left", [a])
    d2 = rx.decide("right", [a])
    d3 = rx.decide("join", [d1, d2])
    t = rx.add_task("t", d3)
    force_done(rx, t)
    res = rx.contradict(f, a)
    assert res["invalidated"] == [d1, d2, d3] and res["reopened"] == [t]
    n = rx.store.q("MATCH (c:Change)-[:ON]->(:R {id: $id}) RETURN count(c) AS n", id=d3)[0]["n"]
    assert n == 1
    assert rx.contradict(f, a)["reopened"] == []  # second time: nothing changes


def test_deep_chain_has_no_depth_cap(rx, write):
    write("s.md", "v1")
    f = rx.remember("f", [rx.file("s.md")])
    a = rx.assume("a", [f])
    prev = rx.decide("d0", [a])
    for i in range(1, 20):
        prev = rx.decide(f"d{i}", [prev])
    t = rx.add_task("leaf", prev)
    force_done(rx, t)
    res = rx.contradict(f, a)
    assert len(res["invalidated"]) == 20 and res["reopened"] == [t]


def test_new_nodes_inherit_upstream_health(rx, write):
    write("s.md", "v1")
    f = rx.remember("f", [rx.file("s.md")])
    a = rx.assume("a", [f])
    rx.verify(a, False)
    d = rx.decide("on a broken assumption", [a])
    assert rx.get(d)["status"] == "invalid"


def test_supersede_moves_tasks_to_new_decision(rx, write):
    g = build_license(rx, write)
    force_done(rx, g["t_cfg"])
    rx.contradict(g["f1"], g["a1"])
    new = rx.decide("Recommend Graphly", [g["a2"]], supersedes=g["d_rec"])
    assert rx.get(g["d_rec"])["status"] == "superseded"
    moved = rx.store.q("MATCH (t:Task)-[:IMPLEMENTS]->(:Decision {id: $d}) RETURN t.id AS id", d=new)
    assert {m["id"] for m in moved} == {g["t_cfg"], g["t_mig"], g["t_doc"]}


def test_topo_raises_on_a_cycle(rx):
    d1 = rx.decide("d1", [])
    d2 = rx.decide("d2", [d1])
    rx._link(d1, "RESTS_ON", d2)                                        # only reachable via the internal API
    with pytest.raises(PlumblineError, match="dependency cycle") as e:
        rx._topo({d1, d2})
    assert d1 in str(e.value) and d2 in str(e.value)
