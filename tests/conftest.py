import pytest

from plumbline import Plumbline


class FakeClock:
    def __init__(self, t: float = 1_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def rx(tmp_path, clock):
    r = Plumbline(str(tmp_path / "test.rl"), root=tmp_path, clock=clock)
    yield r
    r.close()


@pytest.fixture
def write(tmp_path):
    def _write(name: str, text: str):
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return name
    return _write


def force_done(rx: Plumbline, *task_ids: str) -> None:
    """Test helper: mark tasks done without the claim protocol."""
    rx.store.q("UNWIND $ids AS i MATCH (t:Task {id: i}) SET t.status = 'done'", ids=list(task_ids))
