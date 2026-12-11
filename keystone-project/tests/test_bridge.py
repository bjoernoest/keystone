from plumbline import Plumbline, file, url

from keystone.bridge import ingest_plumbline, push, weak_support


def _store(tmp_path):
    (tmp_path / "a.md").write_text("one")
    (tmp_path / "b.md").write_text("two")
    path = str(tmp_path / "sw.rl")
    sw = Plumbline(path, root=tmp_path)
    fa = sw.remember("fact from a", [file("a.md")])
    fb = sw.remember("fact from b", [file("b.md")])
    f1 = sw.remember("docs page one", [url("http://127.0.0.1:9/one")])
    f2 = sw.remember("docs page two", [url("http://127.0.0.1:9/two")])
    ids = {
        "solid": sw.assume("two independent files agree", [fa, fb]),
        "echo": sw.assume("two pages of one vendor", [f1, f2]),
        "bare": sw.assume("nothing behind this"),
    }
    sw.decide("act on the echo", [ids["echo"]])
    sw.close()
    return path, ids


def test_signals_rank_unsupported_and_echo_but_not_solid(tmp_path):
    path, ids = _store(tmp_path)
    by = {s.node: s for s in weak_support(path)}
    assert ids["solid"] not in by
    assert by[ids["bare"]].severity == "unsupported" and by[ids["bare"]].lines == 0
    assert by[ids["echo"]].severity == "echo"
    assert by[ids["echo"]].citations == 2 and by[ids["echo"]].lines == 1
    assert by[ids["echo"]].exposure == 1


def test_changed_source_erodes_support(tmp_path):
    path, ids = _store(tmp_path)
    (tmp_path / "a.md").write_text("changed")
    sw = Plumbline(path, root=tmp_path)
    sw.check()
    sw.close()
    sig = {s.node: s for s in weak_support(path)}[ids["solid"]]
    assert (sig.severity, sig.lines, sig.lines_declared) == ("eroded", 1, 2)
    g = ingest_plumbline(path, surviving=True)
    try:
        assert all(g.get(e["dst"]).get("status") != "stale" for e in g.edges("SUPPORTED_BY"))
    finally:
        g.close()


def test_push_files_each_question_once_and_can_block(tmp_path):
    path, ids = _store(tmp_path)
    sw = Plumbline(path, root=tmp_path)
    sw.add_task("build it", implements=sw.decide("rest on bare", [ids["bare"]]))
    sw.close()
    signals = weak_support(path)
    made = push(path, signals, block=True)
    assert len(made) == len(signals)
    assert push(path, signals) == []
    sw = Plumbline(path, root=tmp_path)
    try:
        qs = {q["about"][0]: q for q in sw.questions()}
        assert qs[ids["bare"]]["text"].startswith("[keystone]")
        assert qs[ids["bare"]]["blocks"]
    finally:
        sw.close()


def test_viewer_bridge_scene_shows_loss_after_source_change():
    from keystone.viewer import bridge_example_data

    d = bridge_example_data()
    before = {s["node"]: s["severity"] for s in d["before"]["signals"]}
    after = {s["node"]: s["severity"] for s in d["after"]["signals"]}
    assert d["ids"]["host"] not in before
    assert after[d["ids"]["host"]] == "eroded"
    assert before[d["ids"]["fast"]] == "echo"
