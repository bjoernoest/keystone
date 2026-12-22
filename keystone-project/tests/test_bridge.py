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


def _claim(tmp_path, name, sources):
    path = str(tmp_path / f"{name}.rl")
    sw = Plumbline(path, root=tmp_path)
    a = sw.assume("claim", [sw.remember(f"fact {i}", [s]) for i, s in enumerate(sources)])
    sw.close()
    return {s.node: s for s in weak_support(path)}.get(a)


def test_press_release_on_five_sites_is_an_echo(tmp_path, monkeypatch):
    from plumbline import sources as src

    release = " ".join(f"release{i}" for i in range(300))

    class Page:
        def __init__(self, address):
            site = " ".join(f"{address[8:13]}chrome{i}" for i in range(80))
            self.body = f"<html><nav>{site} menu</nav><p>{site}</p><p>{release}</p></html>".encode()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            return self.body[:n]

    monkeypatch.setattr(src.urllib.request, "urlopen", lambda req, timeout: Page(req.full_url))
    sig = _claim(tmp_path, "pr", [url(f"https://news{i}.com/pr") for i in range(5)])
    assert (sig.severity, sig.citations, sig.lines) == ("echo", 5, 1)


def test_declared_origin_and_separate_papers(tmp_path, monkeypatch):
    from plumbline import sources as src

    monkeypatch.setattr(src, "hash_url", lambda address, timeout=10.0: src.digest(address))
    copies = [url(f"https://site{i}.com/x", origin="https://acme.com/pr") for i in range(3)]
    assert _claim(tmp_path, "declared", copies).severity == "echo"
    assert _claim(tmp_path, "papers", [url(f"https://arxiv.org/abs/2401.0000{i}") for i in range(3)]) is None
    posts = _claim(tmp_path, "posts", [url(f"https://www.reddit.com/r/x/{i}") for i in range(3)])
    assert posts.lines == 1 and posts.unknown_origin == 3 and "unknown" in posts.message()


def test_origin_can_be_declared_later(tmp_path, monkeypatch):
    from plumbline import sources as src

    monkeypatch.setattr(src, "hash_url", lambda address, timeout=10.0: src.digest(address))
    sw = Plumbline(str(tmp_path / "later.rl"), root=tmp_path)
    try:
        first = sw.remember("x", [url("https://a.com/1")])
        assert sw.remember("x", [url("https://a.com/1", origin="doi:10.1000/1")]) == first
        rows = sw.store.q("MATCH (s:Source) RETURN s.origin AS o")
        assert [r["o"] for r in rows] == ["doi:10.1000/1"]
    finally:
        sw.close()


def test_signal_carries_the_hash_of_every_declared_source(tmp_path):
    path, ids = _store(tmp_path)
    before = {s.node: s for s in weak_support(path, min_lines=9)}[ids["solid"]].evidence
    (tmp_path / "a.md").write_text("changed")
    sw = Plumbline(path, root=tmp_path)
    sw.check()
    sw.close()
    after = {s.node: s for s in weak_support(path)}[ids["solid"]].evidence
    assert set(before) == set(after) and len(before) == 2 and before != after


def test_edit_outside_the_quoted_part_does_not_change_the_evidence(tmp_path):
    (tmp_path / "a.md").write_text("The sky is blue. Grass is green.")
    path = str(tmp_path / "q.rl")
    sw = Plumbline(path, root=tmp_path)
    a = sw.assume("blue", [sw.remember("sky", [file("a.md", quote="The sky is blue")])])
    sw.close()

    def after(text):
        (tmp_path / "a.md").write_text(text)
        sw = Plumbline(path, root=tmp_path)
        sw.check()
        sw.close()
        return {s.node: s for s in weak_support(path)}[a]

    first = after("The sky is blue. Grass is green.")
    second = after("The sky is blue. Grass is brown.")
    assert first.evidence == second.evidence and second.severity == "thin"
    assert after("The sky is grey.").evidence != first.evidence
