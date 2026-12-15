"""Example upstream CNY refund contract. Conversion only, no database access."""
from datetime import datetime
from typing import Mapping

_FIELDS = {"event_id", "purchase_id", "occurred_utc", "refund_minor", "currency", "decision"}
_STATUS = {"accepted": "approved", "waiting": "pending", "declined": "rejected"}


def refund_row(event: Mapping[str, object]) -> tuple[str, str, str, int, str]:
    """Map one event to refunds(refund_id, order_id, refunded_at, amount_cents, status)."""
    if set(event) != _FIELDS or event["currency"] != "CNY":
        raise ValueError("unexpected schema or currency")
    key, order = event["event_id"], event["purchase_id"]
    if any(type(v) is not str or not v.strip() or v != v.strip() for v in (key, order)):
        raise ValueError("invalid identifier")
    amount = event["refund_minor"]
    if type(amount) is not int or not 0 <= amount < 2**63:
        raise ValueError("integer cents required")
    timestamp = event["occurred_utc"]
    if type(timestamp) is not str or len(timestamp) != 20 or not timestamp.isascii():
        raise ValueError("UTC seconds required")
    parsed = datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%SZ")
    if parsed.isoformat() + "Z" != timestamp:
        raise ValueError("noncanonical timestamp")
    status = event["decision"]
    if type(status) is not str or status not in _STATUS:
        raise ValueError("unsupported decision")
    return key, order, timestamp, amount, _STATUS[status]
