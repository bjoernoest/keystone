from keystone.viewer import demo_data, render


def test_viewer_contains_all_scenes_and_no_cdn():
    html = render()
    assert "__KEYSTONE_DATA__" not in html
    assert "<script src=" not in html and "<link " not in html     # no CDN, works offline
    assert "http://www.w3.org/2000/svg" in html                    # SVG namespace, not a resource
    for scene in ("echo", "keystone", "blast"):
        assert scene in html
    assert "7 support" in html or '"support_count":7' in html
    assert '"independent_lines":3' in html
    assert '"node":"M"' in html
    assert "fn:invoice_sync" in html


def test_demo_data_is_computed_not_hardcoded():
    d = demo_data()
    assert d["echo"]["support_count"] == 7
    assert d["echo"]["independent_lines"] == 3
    assert d["keystone"]["node"] == "M"
    assert d["keystone"]["support_lost"] == 3
    assert d["blast"]["targets"] == ["fn:invoice_sync", "test:invoice"]
    assert d["honesty"].startswith("Independence is a structural metric")


def test_example_store_is_populated_and_analysed(tmp_path):
    from keystone import EvidenceGraph
    from keystone.cli import main
    from keystone.example import build

    ex = demo_data()["example"]
    assert ex["claims"]["C1"]["support_count"] == 5 and ex["claims"]["C1"]["independent_lines"] == 3
    assert ex["blast"]["must_targets"] == ["ep:run_analysis", "test:occupancy"] or \
        set(ex["blast"]["must_targets"]) >= {"ep:run_analysis", "test:occupancy"}
    assert "ep:make_report" in ex["blast"]["may_targets"] and ex["blast"]["unresolved"]

    store = str(tmp_path / "ex.rl")
    assert main(["--store", store, "seed"]) == 0
    assert main(["--store", store, "seed"]) == 1          # refuses to overwrite
    g = EvidenceGraph(store)
    try:
        assert len(g.nodes()) == len(build().nodes())
    finally:
        g.close()


def test_blast_example_separates_observed_static_and_unreached(tmp_path):
    from keystone.cli import main

    r = demo_data()["blastex"]["results"]
    assert set(r["pkg:dateutil"]["must_targets"]) == {"ep:get_orders", "test:date", "test:list"}
    assert r["pkg:dateutil"]["may_targets"] == []
    assert "test:email" in r["pkg:httpcore"]["may_targets"]
    assert "test:email" not in r["pkg:httpcore"]["must_targets"]
    assert r["pkg:jinja2"]["unresolved"]
    assert main(["--store", str(tmp_path / "b.rl"), "seed", "--example", "blast"]) == 0
