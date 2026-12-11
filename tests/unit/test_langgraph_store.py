"""PlumblineStore: the LangGraph BaseStore adapter."""
import asyncio

import pytest

pytest.importorskip("langgraph")
from langgraph.store.base import BaseStore  # noqa: E402

from plumbline import Plumbline  # noqa: E402
from plumbline.langgraph_store import PlumblineStore  # noqa: E402

NS = ("atlas", "facts")


@pytest.fixture
def store(tmp_path, clock):
    s = PlumblineStore(Plumbline(str(tmp_path / "s.rl"), root=tmp_path, clock=clock))
    yield s
    s.rx.close()


def status(store, key="k", ns=NS):
    return store.get(ns, key).value["_plumbline"]["status"]


def test_is_a_base_store(store):
    assert isinstance(store, BaseStore)


def test_put_get_roundtrip(store):
    store.put(NS, "k", {"text": "hello", "n": 3})
    item = store.get(NS, "k")
    assert item.namespace == NS and item.key == "k"
    assert {k: v for k, v in item.value.items() if k != "_plumbline"} == {"text": "hello", "n": 3}
    assert item.value["_plumbline"]["status"] == "unverified"
    assert store.get(NS, "missing") is None
    assert store.get(("other",), "k") is None


def test_value_without_text_is_searchable(store):
    store.put(NS, "k", {"colour": "magenta"})
    assert [i.key for i in store.search(NS, query="magenta")] == ["k"]


def test_source_change_marks_item_stale(store, write):
    write("a.md", "v1")
    store.put(NS, "k", {"text": "A says v1", "sources": ["file:a.md"]})
    assert status(store) == "valid"
    write("a.md", "v2")
    assert status(store) == "valid"                 # nothing looked yet
    assert store.check()["stale"]
    item = store.get(NS, "k")
    assert item.value["_plumbline"]["status"] == "stale" and "STALE" in item.value["_plumbline"]["warning"]
    assert [s["key"] for s in store.stale()] == ["k"]


def test_check_on_read(tmp_path, write):
    write("a.md", "v1")
    s = PlumblineStore(str(tmp_path / "s.rl"), root=str(tmp_path), check_on_read=True)
    s.put(NS, "k", {"text": "A", "sources": ["file:a.md"]})
    write("a.md", "v2")
    assert s.get(NS, "k").value["_plumbline"]["status"] == "stale"
    s.close()


def test_verify_clears_stale(store, write):
    write("a.md", "v1")
    store.put(NS, "k", {"text": "A", "sources": ["file:a.md"]})
    write("a.md", "v2")
    store.check()
    store.verify(NS, "k", True, "still fine")
    assert status(store) == "valid"


def test_derived_item_goes_stale_with_its_source(store, write):
    write("a.md", "v1")
    store.put(NS, "base", {"text": "A", "sources": ["file:a.md"]})
    base_id = store.get(NS, "base").value["_plumbline"]["id"]
    store.put(NS, "child", {"text": "B follows from A", "sources": [f"fact:{base_id}"]})
    write("a.md", "v2")
    store.check()
    assert status(store, "child") == "stale"


def test_overwrite_same_text_and_sources_keeps_fact(store, write):
    write("a.md", "v1")
    store.put(NS, "k", {"text": "A", "sources": ["file:a.md"], "n": 1})
    fid = store.get(NS, "k").value["_plumbline"]["id"]
    store.put(NS, "k", {"text": "A", "sources": ["file:a.md"], "n": 2})
    item = store.get(NS, "k")
    assert item.value["n"] == 2 and item.value["_plumbline"]["id"] == fid


def test_overwrite_with_new_text_flags_dependents(store, write):
    write("a.md", "v1")
    store.put(NS, "base", {"text": "A is red", "sources": ["file:a.md"]})
    old_id = store.get(NS, "base").value["_plumbline"]["id"]
    store.put(NS, "child", {"text": "so B", "sources": [f"fact:{old_id}"]})
    store.put(NS, "base", {"text": "A is blue", "sources": ["file:a.md"]})
    assert store.get(NS, "base").value["text"] == "A is blue"
    assert status(store, "base") == "valid"
    assert status(store, "child") == "stale"


def test_delete_retracts_and_flags_dependents(store, write):
    write("a.md", "v1")
    store.put(NS, "base", {"text": "A", "sources": ["file:a.md"]})
    base_id = store.get(NS, "base").value["_plumbline"]["id"]
    store.put(NS, "child", {"text": "B", "sources": [f"fact:{base_id}"]})
    store.delete(NS, "base")
    assert store.get(NS, "base") is None
    assert status(store, "child") == "stale"
    store.delete(NS, "never-existed")               # no error


def test_search_filter_prefix_pagination(store):
    for i in range(5):
        store.put(("a", "x"), f"k{i}", {"text": f"item {i} shared", "n": i, "kind": "even" if i % 2 == 0 else "odd"})
    store.put(("b",), "other", {"text": "item elsewhere shared", "n": 9})
    assert len(store.search(("a",))) == 5
    assert len(store.search(("a", "x"), limit=2)) == 2
    assert [i.key for i in store.search(("a",), limit=2, offset=4)] == ["k4"]
    assert {i.key for i in store.search(("a",), filter={"kind": "even"})} == {"k0", "k2", "k4"}
    assert {i.key for i in store.search(("a",), filter={"n": {"$gte": 3}})} == {"k3", "k4"}
    assert {i.key for i in store.search((), query="elsewhere")} == {"other"}
    top = store.search(("a",), query="item 3")
    assert top and top[0].score is not None and all(i.namespace[0] == "a" for i in top)


def test_search_warns_on_stale(store, write):
    write("a.md", "v1")
    store.put(NS, "k", {"text": "dragonfruit", "sources": ["file:a.md"]})
    write("a.md", "v2")
    store.check()
    [hit] = store.search(NS, query="dragonfruit")
    assert hit.value["_plumbline"]["status"] == "stale"


def test_list_namespaces(store):
    store.put(("a", "x"), "1", {"text": "1"})
    store.put(("a", "y"), "1", {"text": "1"})
    store.put(("b",), "1", {"text": "1"})
    assert store.list_namespaces() == [("a", "x"), ("a", "y"), ("b",)]
    assert store.list_namespaces(prefix=("a",)) == [("a", "x"), ("a", "y")]
    assert store.list_namespaces(suffix=("y",)) == [("a", "y")]
    assert store.list_namespaces(max_depth=1) == [("a",), ("b",)]
    assert store.list_namespaces(limit=1, offset=1) == [("a", "y")]


def test_bad_sources_rejected(store):
    for bad in (["a.md"], ["nope:a.md"], "file:a.md", [3]):
        with pytest.raises(ValueError):
            store.put(NS, "k", {"text": "x", "sources": bad})
    with pytest.raises(ValueError):
        store.put(NS, "k", {"text": "x", "sources": ["fact:f-999"]})
    with pytest.raises(ValueError):
        store.put(NS, "k", {"text": "x", "bad": object()})
    assert store.get(NS, "k") is None               # nothing half-written


def test_async_api(store, write):
    write("a.md", "v1")

    async def run():
        await store.aput(NS, "k", {"text": "async fact", "sources": ["file:a.md"]})
        item = await store.aget(NS, "k")
        hits = await store.asearch(NS, query="async")
        return item, hits

    item, hits = asyncio.run(run())
    assert item.value["text"] == "async fact" and [h.key for h in hits] == ["k"]


def test_persists_across_reopen(tmp_path, write):
    write("a.md", "v1")
    path = str(tmp_path / "s.rl")
    s = PlumblineStore(path, root=str(tmp_path))
    s.put(NS, "k", {"text": "kept", "sources": ["file:a.md"]})
    s.close()
    write("a.md", "v2")
    s = PlumblineStore(path)
    s.check()
    assert s.get(NS, "k").value["_plumbline"]["status"] == "stale"
    s.close()


def test_works_in_a_langgraph_graph(tmp_path, write):
    from langgraph.graph import END, START, StateGraph
    from typing import TypedDict

    write("a.md", "v1")

    class S(TypedDict):
        out: str

    def remember_node(state, *, store: BaseStore):
        store.put(NS, "k", {"text": "graph fact", "sources": ["file:a.md"]})
        return {}

    def read_node(state, *, store: BaseStore):
        return {"out": store.get(NS, "k").value["_plumbline"]["status"]}

    s = PlumblineStore(str(tmp_path / "s.rl"), root=str(tmp_path))
    b = StateGraph(S)
    b.add_node("remember", remember_node)
    b.add_node("read", read_node)
    b.add_edge(START, "remember"); b.add_edge("remember", "read"); b.add_edge("read", END)
    g = b.compile(store=s)
    assert g.invoke({"out": ""})["out"] == "valid"
    write("a.md", "v2")
    s.check()
    assert g.invoke({"out": ""})["out"] == "stale"      # re-putting identical data does not re-verify it
    s.close()


def test_same_text_under_different_keys_stays_separate(store):
    store.put(NS, "a", {"text": "same"})
    store.put(NS, "b", {"text": "same"})
    assert {store.get(NS, "a").key, store.get(NS, "b").key} == {"a", "b"}
    assert store.get(NS, "a").value["_plumbline"]["id"] != store.get(NS, "b").value["_plumbline"]["id"]


def test_roundtrip_of_a_value_without_text_does_not_change_it(store):
    store.put(NS, "k", {"colour": "magenta", "sources": ["user:design"]})
    first = store.get(NS, "k")
    store.put(NS, "k", first.value)                                   # what a caller would write back
    second = store.get(NS, "k")
    assert second.value["_plumbline"]["id"] == first.value["_plumbline"]["id"]
    assert store.rx.get(first.value["_plumbline"]["id"])["text"] == '{"colour": "magenta"}'


def test_search_within_a_namespace_is_not_crowded_out_by_other_namespaces(store):
    store.put(NS, "needle", {"text": "zebra migration protocol"})
    for i in range(120):
        store.put(("other",), f"x{i}", {"text": ("zebra migration protocol " * 20) + f" doc {i}"})
    assert [it.key for it in store.search(NS, query="zebra migration protocol", limit=5)] == ["needle"]
    assert len(store.search((), query="zebra migration protocol", limit=3)) == 3


def test_search_namespace_prefix_does_not_match_a_longer_first_segment(store):
    store.put(("a",), "short", {"text": "unique term"})
    store.put(("ab",), "longer", {"text": "unique term"})
    assert [it.key for it in store.search(("a",), query="unique term")] == ["short"]
    assert {it.key for it in store.search((), query="unique term")} == {"short", "longer"}
    assert [it.key for it in store.search(("a", "x"), query="unique term")] == []
