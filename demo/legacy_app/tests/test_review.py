import pytest

from app.review import check, validator


def test_small_orders_pass():
    assert check(10) == "ok"


def test_big_orders_stop_for_a_human():
    with pytest.raises(Exception):
        check(5000)


def test_validator_builds():
    assert validator([]) is not None
