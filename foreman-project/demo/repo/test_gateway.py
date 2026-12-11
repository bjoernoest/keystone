from gateway import current_client


def test_charge():
    assert current_client().charge("inv-1", "legacy-key-1").startswith("v2:")
