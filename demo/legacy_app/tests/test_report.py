from app.report import summarize


def test_summary():
    assert summarize([{"amount": 2}, {"amount": 3}]) == {"count": 2, "total": 5}
