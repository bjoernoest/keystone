"""Read-only debugger view: one self-contained HTML page (no CDN, works offline)."""
from __future__ import annotations

import json
from importlib import resources

PLACEHOLDER = "/*__PLUMBLINE_DATA__*/null"


def template() -> str:
    return resources.files("plumbline").joinpath("static/viewer.html").read_text()


def render(export: dict, source: str = "") -> str:
    """The viewer with the graph embedded. ``</`` is escaped so data can never close the script tag."""
    data = json.dumps({**export, "source": source}, default=str, sort_keys=True).replace("</", "<\\/")
    page = template()
    assert PLACEHOLDER in page
    return page.replace(PLACEHOLDER, data, 1)
