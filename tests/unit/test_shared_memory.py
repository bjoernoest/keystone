"""Trust and provenance, rationale, lessons, open questions and handoffs."""
import pytest

from plumbline import PlumblineError


# ------------------------------------------------------------------ trust and provenance
def test_confidence_and_author_show_in_recall(rx):
    f = rx.remember("DBX is Apache-2.0", [rx.user("docs")], agent="alice", confidence=0.6)
    [hit] = rx.recall("Apache")
    assert hit["id"] == f and hit["by"] == "alice" and hit["confidence"] == 0.6
    assert "verified_by" not in hit


@pytest.mark.parametrize("bad", [1.5, -0.1, "high", True])
def test_confidence_must_be_between_0_and_1(rx, bad):
    with pytest.raises(PlumblineError):
        rx.remember("x", [rx.user("u")], confidence=bad)
    f = rx.remember("y", [rx.user("u")])
    with pytest.raises(PlumblineError):
        rx.verify(f, True, confidence=bad)


def test_verify_records_who_when_and_how_sure(rx, clock, write):
    write("a.md", "v1")
    f = rx.remember("A says v1", [rx.file("a.md")], agent="alice", confidence=0.5)
    write("a.md", "v2")
    rx.check()
    clock.advance(60)
    rx.verify(f, True, note="re-read it", agent="bob", confidence=0.95)
    [hit] = rx.recall("says")
    assert hit["status"] == "valid" and hit["verified_by"] == "bob" and hit["confidence"] == 0.95
    assert hit["verified_at"] == clock.t and hit["by"] == "alice"


def test_reverifying_an_unchanged_fact_still_records_it(rx, clock):
    f = rx.remember("a fact", [rx.user("u")])
    rx.verify(f, True, agent="bob")
    clock.advance(5)
    rx.verify(f, True, agent="carol")
    assert rx.recall("fact")[0]["verified_by"] == "carol"


def test_verify_without_an_agent_adds_nothing(rx):
    f = rx.remember("a fact", [rx.user("u")])
    rx.verify(f, True)
    hit = rx.recall("fact")[0]
    assert not {"verified_by", "verified_at", "confidence", "by"} & set(hit)


def test_why_shows_trust_fields(rx):
    f = rx.remember("a fact", [rx.user("u")], agent="alice", confidence=0.4)
    node = next(n for n in rx.why(f)["chain"] if n["id"] == f)
    assert node["by"] == "alice" and node["confidence"] == 0.4


# ------------------------------------------------------------------ decision rationale
def test_decision_rationale_and_alternatives_travel_with_the_task(rx):
    f = rx.remember("DBX license", [rx.user("u")])
    a = rx.assume("DBX stays open", [f])
    d = rx.decide("Recommend DBX", [a], rationale="only OSI-open option",
                  alternatives=["Graphly: no free tier", "Colstore: no graph queries"])
    t = rx.add_task("Write config", d)
    ctx = rx.next_step("w", accept=["do_task"])["context"]
    assert rx.get(d)["alternatives"] == ["Graphly: no free tier", "Colstore: no graph queries"]
    assert ctx["implements"]["rationale"] == "only OSI-open option"
    assert ctx["implements"]["alternatives"][0].startswith("Graphly")
    [hit] = rx.recall("Recommend", kinds=["Decision"])
    assert hit["rationale"] == "only OSI-open option" and len(hit["alternatives"]) == 2
    assert next(n for n in rx.why(t)["chain"] if n["id"] == d)["rationale"]


def test_decision_without_rationale_is_unchanged(rx):
    f = rx.remember("DBX license", [rx.user("u")])
    d = rx.decide("Recommend DBX", [rx.assume("DBX stays open", [f])])
    assert "rationale" not in rx.get(d) and "alternatives" not in rx.get(d)


# ------------------------------------------------------------------ lessons
def test_lesson_is_found_by_kind_and_shows_as_a_fact_by_default(rx):
    l = rx.lesson("pinning numpy 2", "breaks the C extension", [rx.user("ci log")], agent="alice")
    plain = rx.remember("numpy is installed", [rx.user("u")])
    assert [h["id"] for h in rx.recall("numpy", kinds=["Lesson"])] == [l]
    assert rx.recall("numpy", kinds=["Lesson"])[0]["kind"] == "Lesson"
    assert {h["id"] for h in rx.recall("numpy")} == {l, plain}
    assert next(h for h in rx.recall("numpy") if h["id"] == l)["type"] == "lesson"
    assert rx.get(l)["tried"] == "pinning numpy 2" and rx.get(l)["by"] == "alice"


def test_a_lesson_goes_stale_when_its_source_changes(rx, write):
    write("req.txt", "numpy==2.0  # broken with our C extension")
    l = rx.lesson("numpy 2", "breaks the C extension", [rx.file("req.txt")])
    write("req.txt", "numpy==2.0  # fixed upstream")
    rx.check()
    [hit] = rx.recall("numpy", kinds=["Lesson"])
    assert hit["status"] == "stale" and "STALE" in hit["warning"]
    assert [s["id"] for s in rx.stale()] == [l]
    rx.verify(l, False, "works now")
    assert rx.recall("numpy", kinds=["Lesson"])[0]["status"] == "contradicted"


def test_same_lesson_twice_is_one_lesson(rx):
    a = rx.lesson("x", "y", [rx.user("u")])
    assert rx.lesson("x", "y", [rx.user("u")]) == a


# ------------------------------------------------------------------ questions
def _plan(rx):
    f = rx.remember("a fact", [rx.user("u")])
    d = rx.decide("Use it", [rx.assume("it works", [f])])
    return rx.add_task("first", d), rx.add_task("second", d)


def test_open_question_blocks_a_task_until_answered(rx):
    t1, t2 = _plan(rx)
    q = rx.ask("Which region?", about=[t1], blocks=[t1], agent="alice")
    step = rx.next_step("w", accept=["do_task"])
    assert step["id"] == t2                              # t1 is not offered
    assert rx.claim("x", t1)["claimed"] is False and "question" in rx.claim("x", t1)["reason"]
    assert rx.questions() == [{"id": q, "text": "Which region?", "status": "open", "by": "alice",
                               "about": [t1], "blocks": [t1], "answer": None}]
    res = rx.answer(q, "eu-west", sources=[rx.user("the user")], agent="bob")
    assert res["unblocked"] == [t1] and res["status"] == "answered"
    assert rx.get(res["answer"])["text"] == "eu-west" and rx.get(res["answer"])["by"] == "bob"
    assert rx.claim("x", t1)["claimed"] is True
    assert rx.questions() == [] and rx.questions("answered")[0]["answer"] == res["answer"]


def test_answer_with_an_existing_fact_or_neither_or_twice(rx):
    f = rx.remember("eu-west", [rx.user("u")])
    q = rx.ask("Which region?")
    with pytest.raises(PlumblineError):
        rx.answer(q)
    with pytest.raises(PlumblineError):
        rx.answer(q, "x", fact=f)
    assert rx.answer(q, fact=f)["answer"] == f
    with pytest.raises(PlumblineError):
        rx.answer(q, fact=f)
    with pytest.raises(PlumblineError):
        rx.answer(rx.assume("not a question"), fact=f)


def test_dismissing_a_question_releases_its_tasks(rx):
    t1, _ = _plan(rx)
    q = rx.ask("Needed?", blocks=[t1])
    assert rx.claim("x", t1)["claimed"] is False
    res = rx.dismiss_question(q, "no longer relevant", agent="alice")
    assert res["unblocked"] == [t1] and rx.questions() == []
    assert rx.claim("x", t1)["claimed"] is True
    assert rx.recall("relevant", kinds=["Note"])[0]["by"] == "alice"


def test_a_task_stays_blocked_while_any_question_is_open(rx):
    t1, _ = _plan(rx)
    q1, q2 = rx.ask("one", blocks=[t1]), rx.ask("two", blocks=[t1])
    assert rx.answer(q1, "x", sources=[rx.user("u")])["unblocked"] == []
    assert rx.answer(q2, "y", sources=[rx.user("u")])["unblocked"] == [t1]


def test_idle_agents_are_told_what_is_open(rx):
    t1, t2 = _plan(rx)
    rx.complete("w", rx.next_step("w", accept=["do_task"])["id"])
    q = rx.ask("Which region?", blocks=[t2])
    idle = rx.next_step("w", accept=["do_task"])
    assert idle["action"] == "idle" and idle["open_questions"] == [{"id": q, "text": "Which region?", "blocks": [t2]}]


def test_ask_validates_what_it_points_at(rx):
    with pytest.raises(PlumblineError):
        rx.ask("x", about=["f-99"])
    f = rx.remember("a fact", [rx.user("u")])
    with pytest.raises(PlumblineError):
        rx.ask("x", blocks=[f])                          # only tasks can be blocked


def test_questions_are_searchable_and_can_be_forgotten(rx):
    t1, _ = _plan(rx)
    q = rx.ask("password is hunter2, right?", blocks=[t1])
    assert [h["id"] for h in rx.recall("hunter2", kinds=["Question"])] == [q]
    assert rx.recall("hunter2") == []                    # not in the default search
    rx.forget(q)
    assert "hunter2" not in str(rx.store.export())
    assert rx.claim("x", t1)["claimed"] is True


# ------------------------------------------------------------------ handoffs
def test_handoffs_newest_first(rx):
    t1, _ = _plan(rx)
    h1 = rx.handoff("alice", "config done; migration half done", about=[t1])
    h2 = rx.handoff("bob", "migration finished, tests next")
    got = rx.handoffs(5)
    assert [h["id"] for h in got] == [h2, h1] and got[1]["about"] == [t1] and got[0]["by"] == "bob"
    assert [h["id"] for h in rx.handoffs(1)] == [h2]
    assert rx.handoffs() == got
    assert [h["id"] for h in rx.recall("migration", kinds=["Handoff"])] == [h2, h1] or \
        {h["id"] for h in rx.recall("migration", kinds=["Handoff"])} == {h1, h2}


def test_handoff_about_unknown_id_is_refused_and_empty_store_has_none(rx):
    assert rx.handoffs() == []
    with pytest.raises(PlumblineError):
        rx.handoff("alice", "x", about=["t-99"])
    assert rx.handoffs() == []


def test_status_counts_questions(rx):
    rx.ask("one")
    q = rx.ask("two")
    rx.dismiss_question(q)
    assert rx.status()["counts"]["Question"] == {"open": 1, "dropped": 1}
