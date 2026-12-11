"""The demo is deterministic and its claims are asserted."""
from keystone.demo import run


def test_demo_runs_and_meets_its_claims(capsys):
    result = run(say=lambda _: None)
    assert result["echo"]["support_count"] == 7
    assert result["echo"]["independent_lines"] == 3
    assert result["keystone"]["node"] == "M"
    assert result["keystone"]["support_lost"] == 3
    assert result["blast_radius"]["targets"] == ["fn:invoice_sync", "test:invoice"]
    assert result["blast_radius"]["rerun_order"] == [
        "pkg:httpcore", "fn:httpx.request", "fn:post_invoice", "fn:invoice_sync", "test:invoice"]
