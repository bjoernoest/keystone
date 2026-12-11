from billing import Invoice, PaymentClient, nightly_export, sync_invoices


def test_sync_invoices():
    assert sync_invoices(PaymentClient(), Invoice("a-1", 12.0)).startswith("charged")


def test_export_date():
    assert nightly_export(Invoice("a-1", 12.0)) == "a-1"
