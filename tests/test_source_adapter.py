import sqlite3
import unittest
from contextlib import closing

from data.seed import SCHEMA
from insightpilot.source_adapter import refund_row


EVENT = dict(event_id="r1", purchase_id="o1", occurred_utc="2026-10-01T01:02:03Z",
             currency="CNY", refund_minor=501, decision="accepted")


class RefundContract(unittest.TestCase):
    def test_real_schema_enforces_order_and_event_keys(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript(SCHEMA)
            insert = "INSERT INTO refunds VALUES (?, ?, ?, ?, ?)"
            row = refund_row(EVENT)
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(insert, row)
            db.execute("INSERT INTO orders VALUES ('o1','c','p','east','web',?,'paid',900)", (row[2],))
            db.execute(insert, row)
            self.assertEqual(db.execute("SELECT * FROM refunds").fetchone(),
                             ("r1", "o1", EVENT["occurred_utc"], 501, "approved"))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(insert, row)

    def test_contract_drift(self):
        for delta in (dict(currency="USD"), dict(refund_minor=True), dict(refund_minor=-1),
                      dict(refund_minor=5.01), dict(refund_minor=2**63), dict(purchase_id=" "),
                      dict(occurred_utc="2026-02-30T00:00:00Z"), dict(decision="approved"), dict(extra=0)):
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                refund_row(EVENT | delta)
        with self.assertRaises(ValueError):
            refund_row({k: v for k, v in EVENT.items() if k != "currency"})
