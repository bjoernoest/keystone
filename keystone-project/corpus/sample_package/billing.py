"""A small realistic billing package used by the Keystone blast-radius demo.

It intentionally contains a reachable chain from the payment client to the
sync entry point, and an unrelated date parser.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Invoice:
    account_id: str
    amount: float


class PaymentClient:
    def charge(self, invoice: Invoice) -> str:
        return _http_request(invoice)


def _http_request(invoice: Invoice) -> str:
    return f"charged {invoice.account_id}"


def validate(invoice: Invoice) -> bool:
    return invoice.amount > 0


def parse_date(value: str) -> str:
    return value.strip()


def sync_invoices(client: PaymentClient, invoice: Invoice) -> str:
    if not validate(invoice):
        raise ValueError("invalid invoice")
    return client.charge(invoice)


def nightly_export(invoice: Invoice) -> str:
    return parse_date(str(invoice.account_id))
