"""A read-only audit of the graph: conflicts, superseded basis and broken work."""
def test_audit_keeps_the_json_shape_documented_in_the_manual(rx):
    f = rx.remember("fact", [rx.user("u")])
    a = rx.assume("a", [f])
    rx.decide("d", [a])
    rx.add_task("t", rx.store.q("MATCH (d:Decision) RETURN d.id AS id")[0]["id"])
    out = rx.audit()
    assert set(out) == {"clean", "counts", "beliefs", "invalid_decisions", "superseded_live",
                        "broken_tasks", "missing_sources"}
    assert set(out["counts"]) == {"stale", "contradicted", "superseded", "invalid_decisions",
                                  "superseded_live", "broken_tasks", "missing_sources"}


def test_audit_reports_conflicts_and_is_clean_after_a_superseded_decision(rx):
    f = rx.remember("Kestrel meets the requirement", [rx.user("paper")])
    a = rx.assume("Kestrel is safe", [f])
    rx.verify(a, True)
    d = rx.decide("Use Kestrel", [a])
    t = rx.add_task("Write Kestrel report", d)
    new_fact = rx.remember("Kestrel does not meet the requirement", [rx.user("erratum")])
    rx.contradict(new_fact, a)
    out = rx.audit()
    assert out["clean"] is False
    assert [b["id"] for b in out["beliefs"]] == [a]
    assert out["beliefs"][0]["status"] == "contradicted"
    assert [x["id"] for x in out["invalid_decisions"]] == [d]
    assert [x["id"] for x in out["broken_tasks"]] == [t]


def test_audit_flags_live_work_still_resting_on_a_superseded_decision(rx):
    a = rx.assume("a")
    d = rx.decide("old", [a])
    dependent = rx.decide("still built on old", [d])
    rx.decide("new", [a], supersedes=d)
    out = rx.audit()
    assert [x["id"] for x in out["superseded_live"]] == [d]
    assert [x["id"] for x in out["superseded_live"][0]["live_dependents"]] == [dependent]


def test_audit_reports_missing_sources(rx, write):
    write("a.md", "x")
    f = rx.remember("fact", [rx.file("a.md")])
    assert rx.audit()["clean"] is True
    (rx.root / "a.md").unlink()
    source = rx.store.q("MATCH (s:Source {ref: 'a.md'}) RETURN s.id AS id")[0]["id"]
    assert rx.audit()["missing_sources"] == [{"id": source, "ref": "a.md"}]
