"""Debugger view (FR-I5): self-contained page with the graph embedded; history is rewindable."""
import json
import re

from plumbline import Plumbline
from plumbline.cli import main
from plumbline.viewer import PLACEHOLDER, render, template


def embedded(html: str) -> dict:
    m = re.search(r"const EMBEDDED = (.*?);\nconst COLS", html, re.S)
    return json.loads(m.group(1).replace("<\\/", "</"))


def test_render_embeds_export_and_cannot_break_out_of_script(rx):
    rx.remember("</script><script>alert(1)</script>", [rx.user("x")])
    html = render(rx.store.export(), source="t.rl")
    assert PLACEHOLDER not in html
    assert "</script><script>alert" not in html          # escaped inside the data
    data = embedded(html)
    assert data["source"] == "t.rl" and data["nodes"][0]["props"]["text"].startswith("</script>")


def test_page_has_no_external_dependencies():
    page = template()
    assert not re.search(r'<(script|link)[^>]+(src|href)="https?://', page)


def test_plumbline_view_writes_file(tmp_path, capsys):
    store = str(tmp_path / "v.rl")
    main(["--store", store, "assume", "x"])
    out = tmp_path / "v.html"
    assert main(["--store", store, "view", "-o", str(out), "--no-open"]) == 0
    assert embedded(out.read_text())["nodes"][0]["label"] == "Assumption"


def test_changes_record_side_properties_for_rewinding(rx, write):
    write("s.md", "v1")
    f = rx.remember("f", [rx.file("s.md")])
    a = rx.assume("a", [f])
    d = rx.decide("d", [a])
    t = rx.add_task("t", d)
    rx.store.q("MATCH (n:Task {id: $t}) SET n.status = 'done'", t=t)
    write("s.md", "v2")
    rx.check()
    rx.verify(a, False)
    new = rx.decide("d2", [rx.assume("b")], supersedes=d)
    ch = rx.store.q("MATCH (c:Change {to: 'reopened'})-[:ON]->(:Task {id: $t}) RETURN c.undo AS u", t=t)[0]
    assert json.loads(ch["u"])["at_risk"] is True              # reopening cleared at_risk; undo restores it
    moved = rx.store.q("MATCH (c:Change {field: 'implements'})-[:ON]->(:Task {id: $t}) "
                       "RETURN c.from AS f, c.to AS to", t=t)
    assert moved == [{"f": d, "to": new}]
    assert rx.get(t)["implements"] == new
