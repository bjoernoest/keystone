"""Agent communication: notices, context with each step, notes, lease renewal, recall, exposure cache."""
import pytest

from plumbline import PlumblineError
from tests.conftest import force_done


@pytest.fixture
def held(rx):
    """A worker holds a task whose assumption is about to be contradicted."""
    a = rx.assume("DBX stays OSS")
    rx.verify(a, True)
    d = rx.decide("Use DBX", [a])
    t = rx.add_task("Write config", d)
    assert rx.next_step("w", accept=["do_task"])["id"] == t
    return {"a": a, "d": d, "t": t}


def test_reopened_while_held_notifies_and_discards(rx, held):
    f = rx.remember("DBX went BSL", [rx.user("blog")])
    rx.contradict(f, held["a"])
    notes = rx.notices("w")
    assert [n["kind"] for n in notes] == ["reopened"]
    assert held["t"] in notes[0]["text"] and f in notes[0]["text"] and held["a"] in notes[0]["text"]
    assert rx.notices("w") == []                                       # marked read
    res = rx.complete("w", held["t"], ["config"])
    assert res["status"] == "discarded" and res["outputs"] == [] and "STOP" in res["reason"]
    assert rx.get(held["t"])["status"] == "reopened"                   # nothing was recorded as done
    with pytest.raises(PlumblineError):                                   # only the first late completion is excused
        rx.complete("w", held["t"], ["config"])


def test_source_change_warns_the_holder(rx, write):
    write("lic.md", "Apache")
    f = rx.remember("DBX is Apache", [rx.file("lic.md")])
    a = rx.assume("DBX stays OSS", [f])
    rx.verify(a, True)
    t = rx.add_task("Write config", rx.decide("Use DBX", [a]))
    rx.next_step("w", accept=["do_task"])
    write("lic.md", "BSL")
    rx.check()
    notes = rx.notices("w")
    assert [n["kind"] for n in notes] == ["at_risk"] and notes[0]["about"] == t


def test_heartbeat_keeps_a_claim_alive(rx, held, clock):
    clock.advance(250)
    assert rx.heartbeat("w") == 1
    clock.advance(250)                                                 # 500 s after the claim, lease 300 s
    assert rx._holder(held["t"]) == "w"
    clock.advance(400)                                                 # no heartbeat: it expires
    assert rx.claim("other", held["t"])["claimed"] is True


def test_verify_step_comes_with_context(rx, write):
    write("lic.md", "Apache")
    f = rx.remember("DBX is Apache", [rx.file("lic.md")])
    a = rx.assume("DBX stays OSS", [f])
    rx.decide("Use DBX", [a])
    rx.verify(a, True)
    write("lic.md", "BSL")
    rx.check()
    step = rx.next_step("r")
    assert (step["action"], step["id"]) == ("verify", f)              # root cause first
    ctx = step["context"]
    assert ctx["sources"] == ["lic.md"] and "source changed" in ctx["reason"]
    assert [x["id"] for x in ctx["assumptions_resting_on_it"]] == [a]


def test_redo_step_explains_itself_after_a_replan(rx, held):
    rx.complete("w", held["t"], ["values.yaml with 3 replicas"])
    f = rx.remember("DBX 5.0 is BSL", [rx.user("blog")])
    rx.contradict(f, held["a"])
    rx.note("researcher", held["a"], "Production use now needs a commercial agreement.")
    new = rx.decide("Use Graphly", [rx.assume("Graphly stays OSS")], supersedes=held["d"])
    step = rx.next_step("w", accept=["redo_task"])
    ctx = step["context"]
    assert step["action"] == "redo_task" and ctx["implements"]["id"] == new
    assert held["a"] in ctx["reason"] and f in ctx["reason"] and held["d"] in ctx["reason"]
    assert ctx["previous_output"] == ["values.yaml with 3 replicas"]
    assert [n["text"] for n in ctx["notes"]] == ["Production use now needs a commercial agreement."]


def test_release_note_reaches_the_next_agent(rx, held):
    rx.release("w", held["t"], note="Half done: replicas decided, storage class open.")
    ctx = rx.next_step("w2", accept=["do_task"])["context"]
    assert ctx["notes"][0]["by"] == "w" and "storage class" in ctx["notes"][0]["text"]


def test_recall_finds_decisions_and_assumptions(rx):
    f = rx.remember("DBX is licensed under Apache-2.0", [rx.user("vendor page")])
    a = rx.assume("DBX stays open source", [f])
    d = rx.decide("Recommend DBX for its license", [a])
    hits = {h["id"]: h for h in rx.recall("DBX license")}
    assert {f, a, d} <= set(hits)
    assert hits[d]["kind"] == "Decision" and hits[d]["rests_on"][0]["id"] == a
    assert [h["kind"] for h in rx.recall("DBX license", kinds=["Fact"])] == ["Fact"]
    rx.verify(a, False)
    assert rx.recall("Recommend DBX")[0]["warning"].startswith("INVALID")


def test_exposure_cache_follows_structure_changes(rx):
    a = rx.assume("x")
    d = rx.decide("d", [a])
    assert rx.exposure(a) == 1
    rx.add_task("t", d)
    assert rx.exposure(a) == 2                                         # new dependent: cache invalidated
    force_done(rx)


def test_release_reopens_the_task_for_the_next_agent(rx, held):
    assert rx.release("w", held["t"])["released"] is True
    assert rx.get(held["t"])["status"] == "open"
    assert rx._holder(held["t"]) is None
    again = rx.next_step("w2", accept=["do_task"])
    assert again["action"] == "do_task" and again["id"] == held["t"]
    assert rx.get(held["t"])["status"] == "claimed"


def test_release_of_a_redo_task_keeps_it_reopened(rx, held):
    f = rx.remember("DBX went BSL", [rx.user("blog")])
    rx.contradict(f, held["a"])
    assert rx.get(held["t"])["status"] == "reopened"
    rx.decide("Use Graphly", [rx.assume("Graphly stays OSS")], supersedes=held["d"])
    assert rx.next_step("w", accept=["redo_task"])["action"] == "redo_task"
    assert rx.release("w", held["t"])["released"] is True
    assert rx.get(held["t"])["status"] == "reopened"


def test_release_without_a_claim_leaves_the_task_alone(rx, held):
    assert rx.release("someone-else", held["t"])["released"] is False
    assert rx.get(held["t"])["status"] == "claimed"                      # w still holds it


def test_recall_ranks_usable_beliefs_above_contradicted_ones(rx):
    a = rx.assume("DBX stays open source")
    rx.remember("DBX stays open source forever, no change is expected", [rx.user("u")])
    rx.verify(a, False)
    hits = rx.recall("DBX open source")
    assert hits[0]["status"] != "contradicted"
    assert {h["status"] for h in hits} == {"contradicted", "unverified"}
    assert hits[-1]["status"] == "contradicted" and hits[-1]["warning"].startswith("CONTRADICTED")
