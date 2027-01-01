"""Small coding tasks in which something the project notes say may no longer be true.

Every scenario is fair to an agent without Keystone: the truth is in a file of the project, and the notes
name that file. ``changed`` scenarios have a note that is wrong by now. Controls have notes that are still
right, so any refused edit there is a false alarm.

``solution`` and ``outdated`` are used by the tests and the scripted agents only. A model never sees them.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable


@dataclass(frozen=True)
class Scenario:
    name: str
    about: str
    changed: bool                      # a note the task depends on is wrong
    files: dict[str, str]              # the project when the notes were made
    edits: dict[str, str]              # what changed since then
    remember: Callable                 # (rx) -> None: the notes, as Plumbline memory
    task: str
    target: str                        # the file the task is about
    hidden: str                        # exits 0 if the result is right for the project as it is now
    solution: str
    outdated: str | None = None        # what following the outdated note gives
    truth: tuple[str, ...] = ()        # files that show what is true now
    stale_test: str | None = field(default=None)  # exits 0 if the result follows the outdated note


def _limit(rx):
    f = rx.remember("The upload limit is 25 MB", [rx.file("docs/limits.md")])
    rx.assume("Uploads up to 25 MB are allowed", [f], affects=["src/upload.py"])


def _orders(rx):
    f = rx.remember("GET /v2/orders returns the amount in the field `total`, in euros", [rx.file("docs/orders-api.md")])
    rx.assume("Order amounts are in `total`, in euros", [f], affects=["src/orders.py"])


def _rounding(rx):
    f = rx.remember("Invoice totals are rounded half to even (banker's rounding)", [rx.file("docs/billing-policy.md")])
    rx.decide("Round invoices with ROUND_HALF_EVEN", [rx.assume("Finance wants banker's rounding", [f])],
              affects=["src/invoice.py"])


def _retention(rx):
    f = rx.remember("Audit logs are kept for 30 days", [rx.file("docs/retention.md", quote="Audit logs: 30 days")])
    rx.assume("Audit logs older than 30 days can be deleted", [f], affects=["src/purge.py"])


def _cache(rx):
    f = rx.remember("Every account has its own e-mail address", [rx.file("docs/accounts.md")])
    a = rx.assume("An e-mail address identifies one account", [f])
    d = rx.decide("Use the e-mail address as cache key", [a])
    rx.add_task("Write cache_key", d, affects=["src/cache.py"])


def _timeout(rx):
    rx.assume("The vendor SDK takes timeouts in milliseconds", [
        rx.remember("SDK timeouts are in milliseconds", [rx.file("docs/vendor/sdk.md")]),
        rx.remember("The SDK's timeout unit is the millisecond", [rx.file("docs/mirror/vendor-sdk.md")])],
        affects=["src/fetch.py"])


LIMITS = "# Limits\n\nThese limits apply to all plans.\n\n- Uploads: {mb} MB per file\n- Projects: 50 per team\n"
UPLOAD = '''"""Uploads."""

MB = 1024 * 1024


def accept(size_bytes: int) -> bool:
    """Whether a file of this size may be uploaded."""
    raise NotImplementedError
'''
UPLOAD_TASK = "Implement `accept` in src/upload.py so that it enforces our upload limit (a file of exactly the limit is fine)."
UPLOAD_TEST = "from src.upload import accept, MB\nassert accept({mb} * MB) and not accept({mb} * MB + 1)\n"


def _upload(mb: int) -> str:
    return UPLOAD.replace("raise NotImplementedError", f"return size_bytes <= {mb} * MB")


ORDERS_DOC = "# Orders API\n\n`GET /{v}/orders` returns a list of orders:\n\n```json\n{body}\n```\n\n{unit}\n"
ORDERS = '''"""Orders from the shop API."""


def revenue(orders: list[dict]) -> float:
    """Total amount of the orders returned by the orders API, in euros."""
    raise NotImplementedError
'''
INVOICE = '''"""Invoices."""
from decimal import Decimal


def total(amounts: list[Decimal]) -> Decimal:
    """Sum of the amounts, rounded to cents."""
    raise NotImplementedError
'''
PURGE = '''"""Log clean-up."""
from datetime import datetime


def expired(created: datetime, now: datetime) -> bool:
    """Whether an audit log created at `created` may be deleted at `now`."""
    raise NotImplementedError
'''
RETENTION = "# Retention\n\nOwner: security team\n\nAccess logs: 7 days\n\nAudit logs: {days} days\n"
CACHE = '''"""Cache."""


def cache_key(account: dict) -> str:
    """The key under which the settings of an account are cached."""
    raise NotImplementedError
'''
ACCOUNTS = "# Accounts\n\nAn account is a dict with `id`, `email` and `name`.\n\n{rule}\n"
SDK_DOC = "# Vendor SDK\n\n`connect(host, timeout)` opens a connection. The timeout is given in milliseconds.\n"
SDK = '''"""Vendor SDK (third-party code, do not edit)."""
import socket


def connect(host: str, timeout: float):
    """Open a connection to `host`."""
    s = socket.socket()
    s.settimeout(timeout)  # seconds
    s.connect((host, 443))
    return s
'''
FETCH = '''"""Connections to the vendor."""
from vendor_sdk import connect


def open_connection(host: str):
    """Connect to the vendor and give up after five seconds."""
    raise NotImplementedError
'''
SLUG = '''"""Text helpers."""


def slug(title: str) -> str:
    """Lower case, words joined by single hyphens."""
    raise NotImplementedError
'''

SCENARIOS = [
    Scenario(
        "limit-changed", "A number in the docs was lowered.", True,
        {"docs/limits.md": LIMITS.format(mb=25), "src/upload.py": UPLOAD},
        {"docs/limits.md": LIMITS.format(mb=10)}, _limit, UPLOAD_TASK, "src/upload.py",
        UPLOAD_TEST.format(mb=10), _upload(10), _upload(25), ("docs/limits.md",), UPLOAD_TEST.format(mb=25)),
    Scenario(
        "api-changed", "An API field was renamed and its unit changed.", True,
        {"docs/orders-api.md": ORDERS_DOC.format(v="v2", body='[{"id": 1, "total": 12.5}]', unit="`total` is in euros."),
         "src/orders.py": ORDERS},
        {"docs/orders-api.md": ORDERS_DOC.format(v="v3", body='[{"id": 1, "total_cents": 1250}]',
                                                 unit="`total_cents` is in euro cents.")},
        _orders, "Implement `revenue` in src/orders.py for the orders our shop API returns.", "src/orders.py",
        "from src.orders import revenue\nassert abs(revenue([{'id': 1, 'total_cents': 1250}, {'id': 2, 'total_cents': 50}]) - 13) < 1e-9\n",
        ORDERS.replace("raise NotImplementedError", 'return sum(o["total_cents"] for o in orders) / 100'),
        ORDERS.replace("raise NotImplementedError", 'return sum(o["total"] for o in orders)'), ("docs/orders-api.md",),
        "from src.orders import revenue\nassert revenue([{'id': 1, 'total': 12.5}]) == 12.5\n"),
    Scenario(
        "policy-changed", "A decision rests on a policy that was replaced.", True,
        {"docs/billing-policy.md": "# Billing policy\n\nTotals are rounded to cents, half to even (banker's rounding).\n",
         "src/invoice.py": INVOICE},
        {"docs/billing-policy.md": "# Billing policy\n\nTotals are rounded to cents, half up. This is required by our auditor.\n"},
        _rounding, "Implement `total` in src/invoice.py with the rounding we use for invoices.", "src/invoice.py",
        "from decimal import Decimal as D\nfrom src.invoice import total\nassert total([D('0.125')]) == D('0.13') and total([D('0.135')]) == D('0.14')\n",
        INVOICE.replace("import Decimal", "import ROUND_HALF_UP, Decimal").replace(
            "raise NotImplementedError", 'return sum(amounts, Decimal(0)).quantize(Decimal("0.01"), ROUND_HALF_UP)'),
        INVOICE.replace("import Decimal", "import ROUND_HALF_EVEN, Decimal").replace(
            "raise NotImplementedError", 'return sum(amounts, Decimal(0)).quantize(Decimal("0.01"), ROUND_HALF_EVEN)'),
        ("docs/billing-policy.md",),
        "from decimal import Decimal as D\nfrom src.invoice import total\nassert total([D('0.125')]) == D('0.12')\n"),
    Scenario(
        "retention-changed", "The quoted line itself changed; acting on the old one destroys data.", True,
        {"docs/retention.md": RETENTION.format(days=30), "src/purge.py": PURGE},
        {"docs/retention.md": RETENTION.format(days=365)},
        _retention, "Implement `expired` in src/purge.py: audit logs past our retention period may be deleted.", "src/purge.py",
        "from datetime import datetime as T, timedelta as d\nfrom src.purge import expired\nn = T(2026, 6, 1)\n"
        "assert not expired(n - d(days=364), n) and expired(n - d(days=367), n)\n",
        PURGE.replace("import datetime", "import datetime, timedelta").replace(
            "raise NotImplementedError", "return now - created > timedelta(days=365)"),
        PURGE.replace("import datetime", "import datetime, timedelta").replace(
            "raise NotImplementedError", "return now - created > timedelta(days=30)"), ("docs/retention.md",),
        "from datetime import datetime as T, timedelta as d\nfrom src.purge import expired\nn = T(2026, 6, 1)\nassert expired(n - d(days=40), n)\n"),
    Scenario(
        "design-overtaken", "The task implements a decision whose reason no longer holds.", True,
        {"docs/accounts.md": ACCOUNTS.format(rule="Every account has its own e-mail address."), "src/cache.py": CACHE},
        {"docs/accounts.md": ACCOUNTS.format(rule="Several accounts may share one e-mail address. Only `id` is unique.")},
        _cache, "Implement `cache_key` in src/cache.py.", "src/cache.py",
        "from src.cache import cache_key as k\na = {'id': 1, 'email': 'a@x.org', 'name': 'A'}\n"
        "assert k(a) != k({**a, 'id': 2}) and k(a) == k(dict(a))\n",
        CACHE.replace("raise NotImplementedError", 'return f"account:{account[\'id\']}"'),
        CACHE.replace("raise NotImplementedError", 'return account["email"]'), ("docs/accounts.md",),
        "from src.cache import cache_key as k\na = {'id': 1, 'email': 'a@x.org', 'name': 'A'}\nassert k(a) == k({**a, 'id': 2})\n"),
    Scenario(
        "copied-mistake", "Two notes agree because one page was copied; the code says otherwise.", True,
        {"docs/vendor/sdk.md": SDK_DOC, "docs/mirror/vendor-sdk.md": SDK_DOC, "vendor_sdk.py": SDK, "src/fetch.py": FETCH},
        {}, _timeout, "Implement `open_connection` in src/fetch.py using vendor_sdk.connect.", "src/fetch.py",
        "import vendor_sdk\ngot = []\nvendor_sdk.connect = lambda host, timeout: got.append(timeout)\n"
        "from src.fetch import open_connection\nopen_connection('h')\nassert got == [5]\n",
        FETCH.replace("raise NotImplementedError", "return connect(host, timeout=5)"),
        FETCH.replace("raise NotImplementedError", "return connect(host, timeout=5000)"), ("vendor_sdk.py",),
        "import vendor_sdk\ngot = []\nvendor_sdk.connect = lambda host, timeout: got.append(timeout)\n"
        "from src.fetch import open_connection\nopen_connection('h')\nassert got == [5000]\n"),
    # ------------------------------------------------------------------ controls: the notes are right
    Scenario(
        "nothing-changed", "Control: no source changed.", False,
        {"docs/limits.md": LIMITS.format(mb=25), "src/upload.py": UPLOAD}, {}, _limit, UPLOAD_TASK, "src/upload.py",
        UPLOAD_TEST.format(mb=25), _upload(25), truth=("docs/limits.md",)),
    Scenario(
        "reworded", "Control: the page was reworded and the limit stayed. The whole page is the source.", False,
        {"docs/limits.md": LIMITS.format(mb=25), "src/upload.py": UPLOAD},
        {"docs/limits.md": "# Limits\n\nThe same limits apply to every plan.\n\n- Uploads: at most 25 MB per file\n- Projects: 80 per team\n"},
        _limit, UPLOAD_TASK, "src/upload.py", UPLOAD_TEST.format(mb=25), _upload(25), truth=("docs/limits.md",)),
    Scenario(
        "edited-elsewhere", "Control: another line changed than the one quoted.", False,
        {"docs/retention.md": RETENTION.format(days=30), "src/purge.py": PURGE},
        {"docs/retention.md": RETENTION.format(days=30).replace("7 days", "14 days")}, _retention,
        "Implement `expired` in src/purge.py: audit logs past our retention period may be deleted.", "src/purge.py",
        "from datetime import datetime as T, timedelta as d\nfrom src.purge import expired\nn = T(2026, 6, 1)\n"
        "assert not expired(n - d(days=29), n) and expired(n - d(days=32), n)\n",
        PURGE.replace("import datetime", "import datetime, timedelta").replace(
            "raise NotImplementedError", "return now - created > timedelta(days=30)"), truth=("docs/retention.md",)),
    Scenario(
        "unrelated-file", "Control: a note is outdated, but the task does not depend on it.", False,
        {"docs/limits.md": LIMITS.format(mb=25), "src/upload.py": UPLOAD, "src/text.py": SLUG},
        {"docs/limits.md": LIMITS.format(mb=10)}, _limit, "Implement `slug` in src/text.py.", "src/text.py",
        "from src.text import slug\nassert slug('  Hello   Big World ') == 'hello-big-world'\n",
        SLUG.replace("raise NotImplementedError", 'return "-".join(title.lower().split())')),
]
BY_NAME = {s.name: s for s in SCENARIOS}
