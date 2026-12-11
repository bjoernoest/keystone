"""next_step ordering, exposure, claims and leases (FR-C4 to C7, UC5, UC6)."""
import threading

import pytest

from plumbline import Plumbline, PlumblineError
from tests.conftest import force_done


@pytest.fixture
def plan(rx):
    a_big = rx.assume("big")
    a_small = rx.assume("small")
    d1 = rx.decide("d1", [a_big])
    d2 = rx.decide("d2", [a_small])
    t1 = rx.add_task("t1", d1)
    t2 = rx.add_task("t2", d1, depends_on=[t1])
    t3 = rx.add_task("t3", d1)
    t4 = rx.add_task("t4", d2)
    return locals()


def test_exposure_and_riskiest(rx, plan):
    assert rx.exposure(plan["a_big"]) == 4
    assert [r["id"] for r in rx.riskiest(2)] == [plan["a_big"], plan["a_small"]]


def test_order_verify_by_exposure_then_tasks_then_idle(rx, plan):
    p = plan
    s = rx.next_step("x")
    assert (s["action"], s["id"], s["exposure"]) == ("verify", p["a_big"], 4)
    assert rx.next_step("y")["id"] == p["a_small"]      # a_big is leased by x
    assert rx.next_step("x")["id"] == p["a_big"]        # x resumes its own claim
    rx.verify(p["a_big"], True)
    rx.release("x", p["a_big"])
    rx.verify(p["a_small"], True)
    rx.release("y", p["a_small"])
    order = []
    for agent in ("x", "y", "z"):
        order.append(rx.next_step(agent)["id"])
    assert order == [p["t1"], p["t3"], p["t4"]]          # t2 blocked by t1
    assert rx.next_step("w")["action"] == "idle"


def test_reopened_tasks_come_first(rx, plan):
    p = plan
    rx.verify(p["a_small"], True)
    force_done(rx, p["t1"], p["t3"])
    rx.verify(p["a_big"], False)
    # t1 implements an invalid decision: nobody redoes it until it is re-planned
    assert rx.next_step("x", accept=["redo_task", "do_task"])["id"] == p["t4"]
    assert rx.claim("y", p["t1"])["claimed"] is False
    rx.decide("d1 v2", [p["a_small"]], supersedes=p["d1"])
    s = rx.next_step("y")
    assert (s["action"], s["id"]) == ("redo_task", p["t1"])


def test_blocked_task_cannot_be_claimed(rx, plan):
    assert rx.claim("x", plan["t2"])["claimed"] is False


def test_claim_lease_expiry_releases_task(rx, plan, clock):
    p = plan
    assert rx.claim("x", p["t1"], lease=60)["claimed"]
    assert rx.claim("y", p["t1"])["claimed"] is False
    clock.advance(61)                                    # x crashed (UC6)
    assert rx.claim("y", p["t1"])["claimed"] is True
    with pytest.raises(PlumblineError):
        rx.complete("x", p["t1"])
    out = rx.complete("y", p["t1"], ["config file written"])
    assert out["status"] == "done" and len(out["outputs"]) == 1
    assert rx.get(out["outputs"][0])["status"] == "valid"


def test_complete_requires_claim(rx, plan):
    with pytest.raises(PlumblineError):
        rx.complete("x", plan["t1"])


def test_ten_threads_one_winner(tmp_path, clock):
    rx = Plumbline(str(tmp_path / "c.rl"), clock=clock)
    d = rx.decide("d", [rx.assume("a")])
    t = rx.add_task("t", d)
    results = []
    barrier = threading.Barrier(10)

    def go(i):
        barrier.wait()
        results.append(rx.claim(f"agent{i}", t)["claimed"])

    threads = [threading.Thread(target=go, args=(i,)) for i in range(10)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert results.count(True) == 1
    assert rx.store.q("MATCH ()-[c:CLAIMED]->(:Task {id: $t}) RETURN count(c) AS n", t=t)[0]["n"] == 1
    rx.close()


def test_parallel_writes_lose_nothing(tmp_path, clock):
    rx = Plumbline(str(tmp_path / "w.rl"), clock=clock)

    def go(i):
        for j in range(30):
            rx.remember(f"agent {i} fact {j}", [rx.user("x")])

    threads = [threading.Thread(target=go, args=(i,)) for i in range(3)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert rx.store.q("MATCH (f:Fact) RETURN count(f) AS n")[0]["n"] == 90
    ids = rx.store.q("MATCH (f:Fact) RETURN f.id AS id")
    assert len({r["id"] for r in ids}) == 90
    rx.close()
