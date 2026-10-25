"""Tests for rails/paypal.sync_paid and scripts/paypal-sync.py. No network: a fake transport plays the sandbox.
Run from the repo root:  python3 -m unittest discover -s tests -v
"""
import importlib.util
import io
import json
import socket
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from datetime import datetime, timedelta, timezone

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from rails import paypal  # noqa: E402
from rails.paypal import PayPalRail, book_payment, sync_paid  # noqa: E402
from test_paypal_rail import SIG  # noqa: E402

PAID = {"currency_code": "USD", "value": "480.00"}


class FakeBook:
    """PayPal sandbox with several invoices, answered by id (shapes from vendor/paypal/invoicing_v2.json)."""

    def __init__(self, invoices):
        self.invoices = {i["id"]: i for i in invoices}
        self.calls, self.fail = [], set()

    def __call__(self, method, url, headers, body):
        path = url.replace(paypal.SANDBOX, "")
        self.calls.append((method, path))
        if path == "/v1/oauth2/token":
            return 200, json.dumps({"access_token": "A21-token", "expires_in": 32400}).encode()
        if path == "/v1/notifications/verify-webhook-signature":
            return 200, json.dumps({"verification_status": "SUCCESS"}).encode()
        if method == "GET" and path.startswith("/v2/invoicing/invoices/"):
            pid = path.rsplit("/", 1)[1]
            if pid in self.fail:
                return 500, b"{}"
            return (200, json.dumps(self.invoices[pid]).encode()) if pid in self.invoices else (404, b"{}")
        return 404, b"{}"

    def gets(self):
        return [p.rsplit("/", 1)[1] for m, p in self.calls if m == "GET"]


def pp(pid, ref, status="PAID", value: "str | None" = "480.00"):
    inv = {"id": pid, "status": status, "detail": {"reference": ref, "currency_code": "USD"}}
    if value is not None:
        inv["payments"] = {"paid_amount": {"currency_code": "USD", "value": value}}
    return inv


def make_db(path=":memory:"):
    con = sqlite3.connect(path, isolation_level=None)
    con.executescript((ROOT / "app" / "schema.sql").read_text())
    con.execute("INSERT INTO pymes (id, name) VALUES ('PYME-ACME', 'Acme')")
    con.execute("INSERT INTO debtors (id, pyme_id, name, contact_email, consent, opt_out)"
                " VALUES ('DBT-1','PYME-ACME','Padilla SA','pagos@padilla.example',1,0)")
    return con


def add_invoice(con, iid, pid=None, sent=True, cents=48000):
    meta = {"paypal_invoice_id": pid, "paypal_sent": sent} if pid else {}
    con.execute("INSERT INTO invoices (id, pyme_id, debtor_id, amount_cents, due_date, metadata_json)"
                " VALUES (?, 'PYME-ACME', 'DBT-1', ?, '2026-09-01', ?)", (iid, cents, json.dumps(meta)))


def earned(con):
    return con.execute("SELECT COALESCE(SUM(amount_cents),0), COUNT(*) FROM ledger WHERE kind='earn'").fetchone()


def status(con, iid):
    return con.execute("SELECT status FROM invoices WHERE id = ?", (iid,)).fetchone()[0]


class SyncTests(unittest.TestCase):
    def test_books_once_closes_and_then_stops_reading(self):
        con = make_db()
        add_invoice(con, "INV-1", "INV2-AAAA")
        fake = FakeBook([pp("INV2-AAAA", "INV-1")])
        rail = PayPalRail("id", "secret", transport=fake)
        self.assertEqual([(r["status"], r["delta_cents"]) for r in sync_paid(rail, con)], [("booked", 48000)])
        self.assertEqual((earned(con), status(con, "INV-1")), ((48000, 1), "paid"))
        self.assertEqual(sync_paid(rail, con), [])                       # closed: not read again
        self.assertEqual(fake.gets(), ["INV2-AAAA"])

    def test_only_invoices_sent_on_paypal_are_read(self):
        con = make_db()
        add_invoice(con, "INV-1")                                         # never on PayPal
        add_invoice(con, "INV-2", "INV2-DRAFT", sent=False)                # draft left by a failed send
        add_invoice(con, "INV-3", "INV2-SENT")
        fake = FakeBook([pp("INV2-DRAFT", "INV-2"), pp("INV2-SENT", "INV-3", "SENT", None)])
        out = sync_paid(PayPalRail("id", "secret", transport=fake), con)
        self.assertEqual(fake.gets(), ["INV2-SENT"])
        self.assertEqual([(r["invoice_id"], r["status"]) for r in out], [("INV-3", "not_booked")])
        self.assertEqual(earned(con), (0, 0))

    def test_a_paypal_invoice_that_points_elsewhere_books_nothing(self):
        con = make_db()
        add_invoice(con, "INV-1", "INV2-AAAA")
        add_invoice(con, "INV-2", "INV2-BBBB")
        fake = FakeBook([pp("INV2-AAAA", "INV-2"), pp("INV2-BBBB", "INV-2", value="100.00")])
        fake.invoices["INV2-BBBB"]["id"] = "INV2-CCCC"                     # PayPal answers another invoice
        out = sync_paid(PayPalRail("id", "secret", transport=fake), con)
        self.assertEqual([r["status"] for r in out], ["error", "error"])
        self.assertEqual(earned(con), (0, 0))
        self.assertEqual((status(con, "INV-1"), status(con, "INV-2")), ("open", "open"))

    def test_one_failing_invoice_does_not_stop_the_others(self):
        con = make_db()
        add_invoice(con, "INV-1", "INV2-AAAA")
        add_invoice(con, "INV-2", "INV2-BBBB")
        fake = FakeBook([pp("INV2-AAAA", "INV-1"), pp("INV2-BBBB", "INV-2")])
        fake.fail.add("INV2-AAAA")
        out = sync_paid(PayPalRail("id", "secret", transport=fake), con)
        self.assertEqual([(r["invoice_id"], r["status"]) for r in out], [("INV-1", "error"), ("INV-2", "booked")])
        self.assertIn("HTTP 500", out[0]["why"])
        self.assertEqual(earned(con), (48000, 1))
        self.assertFalse(con.in_transaction)

    def test_a_get_without_answer_does_not_stop_the_others(self):
        # The same promise when the GET of one invoice gets no answer at all (socket.timeout): before H1 the timeout
        # escaped sync_paid and the invoices after it were never read (measured on 8bb0fa9: TimeoutError, 0 booked).
        con = make_db()
        add_invoice(con, "INV-1", "INV2-AAAA")
        add_invoice(con, "INV-2", "INV2-BBBB")
        fake = FakeBook([pp("INV2-AAAA", "INV-1"), pp("INV2-BBBB", "INV-2")])

        def transport(method, url, headers, body):
            if method == "GET" and url.endswith("/INV2-AAAA"):
                raise socket.timeout("timed out")
            return fake(method, url, headers, body)
        out = sync_paid(PayPalRail("id", "secret", transport=transport), con)
        self.assertEqual([(r["invoice_id"], r["status"]) for r in out], [("INV-1", "error"), ("INV-2", "booked")])
        self.assertIn("no answer", out[0]["why"])
        self.assertEqual(earned(con), (48000, 1))
        self.assertFalse(con.in_transaction)

    def test_after_the_webhook_the_sync_books_zero(self):
        con = make_db()
        add_invoice(con, "INV-1", "INV2-AAAA")
        partial = pp("INV2-AAAA", "INV-1", "PARTIALLY_PAID", "200.00")
        book_payment(con, partial, "WH-1")                                  # what the webhook booked
        fake = FakeBook([partial])
        out = sync_paid(PayPalRail("id", "secret", transport=fake), con)
        self.assertEqual([(r["status"], r["delta_cents"]) for r in out], [("duplicate", 0)])
        self.assertEqual((earned(con), status(con, "INV-1")), ((20000, 1), "open"))

    def test_pending_books_nothing_and_stays_open(self):
        con = make_db()
        add_invoice(con, "INV-1", "INV2-AAAA")
        fake = FakeBook([pp("INV2-AAAA", "INV-1", "PAYMENT_PENDING")])
        out = sync_paid(PayPalRail("id", "secret", transport=fake), con)
        self.assertEqual(out[0]["status"], "not_booked")
        self.assertEqual((earned(con), status(con, "INV-1")), ((0, 0), "open"))


def load_cli():
    spec = importlib.util.spec_from_file_location("paypal_sync_cli", ROOT / "scripts" / "paypal-sync.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class CliTests(unittest.TestCase):
    def test_refuses_without_credentials_before_any_call(self):
        cli = load_cli()
        cli.credentials = lambda: None
        made = []
        err = io.StringIO()
        with redirect_stderr(err):
            code = cli.main(["--db", ":memory:"], rail_factory=lambda *a: made.append(a))
        self.assertEqual((code, made), (2, []))
        self.assertIn("refused", err.getvalue())

    def test_books_and_learns_from_the_paid_touch(self):
        cli = load_cli()
        cli.credentials = lambda: ("id", "secret")
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / "settle.db")
            con = make_db(path)
            add_invoice(con, "INV-1", "INV2-AAAA")
            touched = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()  # inside the 7-day window
            con.execute("INSERT INTO attempts (ts, invoice_id, debtor_id, channel, metadata_json) VALUES"
                        " (?, 'INV-1', 'DBT-1', 'email', '{\"rail\": \"paypal\"}')", (touched,))
            fake = FakeBook([pp("INV2-AAAA", "INV-1")])
            out = io.StringIO()
            with redirect_stdout(out):
                code = cli.main(["--db", path], rail_factory=lambda i, s: PayPalRail(i, s, transport=fake))
            summary = json.loads(out.getvalue().splitlines()[-1])
            self.assertEqual(code, 0)
            self.assertEqual((summary["booked_cents"], summary["attempts_resolved"]["paid"]), (48000, 1))
            self.assertEqual(con.execute("SELECT outcome FROM attempts").fetchone()[0], "paid")
            con.close()


if __name__ == "__main__":
    unittest.main()
