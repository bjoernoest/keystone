from app.report import summarize


def test_summarize():
    assert summarize([1]) == "1 suppliers reviewed"
