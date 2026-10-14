"""Tests for POST /paypal/webhook (app/paypal_webhook.py) and its wiring into the sidecar.
Needs fastapi + httpx (TestClient); without them the module is skipped with the reason printed.
Run from the repo root:  python3 -m unittest discover -s tests -v
"""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    HAVE_WEB = True
except ImportError:  # the rail itself is stdlib only
    HAVE_WEB = False

from rails.paypal import PayPalRail  # noqa: E402
from test_paypal_rail import SIG, FakePayPal  # noqa: E402
from test_paypal_sync import make_db, add_invoice, earned, status  # noqa: E402

EVENT = {"id": "WH-1", "event_type": "INVOICING.INVOICE.PAID", "resource_type": "invoices",
         "resource": {"invoice": {"id": "INV2-AAAA-BBBB-CCCC-DDDD"}}}


@unittest.skipUnless(HAVE_WEB, "fastapi/httpx not installed (pip install fastapi httpx)")
class WebhookRouteTests(unittest.TestCase):
    def setUp(self):
        from paypal_webhook import make_router
        self.dir = tempfile.TemporaryDirectory()
        self.path = str(Path(self.dir.name) / "settle.db")
        con = make_db(self.path)
        add_invoice(con, "INV-0101", "INV2-AAAA-BBBB-CCCC-DDDD")
        con.close()
        self.fake = FakePayPal()
        self.fake.invoice.update(status="PAID", payments={"paid_amount": {"currency_code": "USD", "value": "480.00"}})
        self.events, self.configured = [], True

        async def broadcast(ev):
            self.events.append(ev)

        app = FastAPI()
        app.include_router(make_router(
            lambda: self.path, broadcast, lambda: {"running_pnl_usd": 4.8, "cost_per_recovery_7d": None},
            rail_factory=lambda: PayPalRail("id", "secret", transport=self.fake) if self.configured else None,
            webhook_id=lambda: "WEBHOOKID1" if self.configured else None))
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.dir.cleanup()

    def post(self, body, headers=SIG):
        raw = body if isinstance(body, bytes) else json.dumps(body, separators=(",", ":")).encode()
        return self.client.post("/paypal/webhook", content=raw, headers={**headers, "Content-Type": "application/json"})

    def db(self):
        return sqlite3.connect(self.path)

    def test_verified_payment_books_once_and_reaches_the_dashboard(self):
        r = self.post(EVENT)
        self.assertEqual((r.status_code, r.json()["status"], r.json()["delta_cents"]), (200, "booked", 48000))
        con = self.db()
        self.assertEqual((earned(con), status(con, "INV-0101")), ((48000, 1), "paid"))
        self.assertEqual(len(self.events), 1)
        ev = self.events[0]
        self.assertEqual((ev["type"], ev["rail"], ev["invoice_id"], ev["recovery_usd"], ev["commission_usd"]),
                         ("earn", "paypal", "INV-0101", 480.0, 0.0))
        self.assertEqual(ev["running_pnl_usd"], 4.8)
        verify = next(c for c in self.fake.calls if c[1] == "/v1/notifications/verify-webhook-signature")
        self.assertEqual(json.loads(verify[3])["webhook_id"], "WEBHOOKID1")
        self.assertIn(("GET", "/v2/invoicing/invoices/INV2-AAAA-BBBB-CCCC-DDDD"), self.fake.paths())

    def test_a_replay_is_acknowledged_books_zero_and_is_not_broadcast(self):
        self.post(EVENT)
        r = self.post(EVENT)
        self.assertEqual((r.status_code, r.json()["status"]), (200, "duplicate"))
        self.assertEqual((earned(self.db()), len(self.events)), ((48000, 1), 1))

    def test_a_signature_paypal_does_not_verify_is_400_and_books_nothing(self):
        self.fake.verification = "FAILURE"
        self.assertEqual(self.post(EVENT).status_code, 400)
        self.assertEqual(self.post(EVENT, headers={}).status_code, 400)
        self.assertEqual((earned(self.db()), self.events), ((0, 0), []))

    def test_not_configured_is_503_without_any_call(self):
        self.configured = False
        self.assertEqual(self.post(EVENT).status_code, 503)
        self.assertEqual((self.fake.calls, earned(self.db())), ([], (0, 0)))

    def test_a_body_that_is_not_a_json_object_is_400_without_calls(self):
        for raw in (b"not json", b"[1, 2]"):
            self.assertEqual(self.post(raw).status_code, 400)
        self.assertEqual(self.fake.calls, [])

    def test_other_events_are_acknowledged_without_calls(self):
        r = self.post({**EVENT, "event_type": "INVOICING.INVOICE.UPDATED"})
        self.assertEqual((r.status_code, r.json()["status"], self.fake.calls), (200, "ignored", []))

    def test_when_paypal_fails_the_event_is_not_acknowledged_and_nothing_is_booked(self):
        from paypal_webhook import make_router
        real = self.fake

        def broken(method, url, headers, body):                     # verification works, the GET fails
            return (500, b"{}") if method == "GET" else real(method, url, headers, body)

        async def broadcast(ev):
            self.events.append(ev)
        app = FastAPI()
        app.include_router(make_router(lambda: self.path, broadcast, lambda: {},
                                       rail_factory=lambda: PayPalRail("id", "secret", transport=broken),
                                       webhook_id=lambda: "WEBHOOKID1"))
        with TestClient(app) as c:
            r = c.post("/paypal/webhook", content=json.dumps(EVENT).encode(), headers=SIG)
        self.assertEqual(r.status_code, 502)
        con = self.db()
        self.assertEqual((earned(con), status(con, "INV-0101"), self.events), ((0, 0), "open", []))

    def test_an_invoice_that_is_not_ours_is_200_so_paypal_does_not_retry(self):
        self.fake.invoice["detail"]["reference"] = "OTRA-REF"          # Ayanami's review of 6a3acd0, note 3
        for _ in range(2):
            r = self.post(EVENT)
            self.assertEqual((r.status_code, r.json()["status"]), (200, "not_ours"))
        self.assertEqual((earned(self.db()), self.events), ((0, 0), []))

    def test_pending_is_acknowledged_and_not_broadcast(self):
        self.fake.invoice["status"] = "PAYMENT_PENDING"
        r = self.post(EVENT)
        self.assertEqual((r.status_code, r.json()["status"], self.events), (200, "not_booked", []))


@unittest.skipUnless(HAVE_WEB, "fastapi/httpx not installed (pip install fastapi httpx)")
class SidecarWiringTests(unittest.TestCase):
    def test_the_sidecar_serves_the_paypal_route_and_refuses_until_configured(self):
        try:
            import stripe  # noqa: F401  (the sidecar imports it at module level)
        except ImportError:
            self.skipTest("stripe not installed (the sidecar needs it)")
        import rails.env as env
        saved = {k: os.environ.pop(k, None) for k in ("PAYPAL_CLIENT_ID", "PAYPAL_CLIENT_SECRET", "PAYPAL_WEBHOOK_ID")}
        old_file = env.PAYPAL_ENV
        with tempfile.TemporaryDirectory() as d:
            os.environ["SETTLE_DB"] = str(Path(d) / "settle.db")
            os.environ["SETTLE_STATIC"] = str(Path(d) / "static")
            env.PAYPAL_ENV = Path(d) / "missing.env"
            try:
                import importlib
                import sidecar
                importlib.reload(sidecar)
                # FastAPI 0.143 wraps included routers (no flat path list): the answer itself is the proof.
                with TestClient(sidecar.app) as c:
                    r = c.post("/paypal/webhook", content=json.dumps(EVENT).encode(), headers=SIG)
                self.assertEqual((r.status_code, r.json()["detail"]), (503, "paypal_not_configured"))
            finally:
                env.PAYPAL_ENV = old_file
                for k in ("SETTLE_DB", "SETTLE_STATIC"):
                    os.environ.pop(k, None)
                for k, v in saved.items():
                    if v is not None:
                        os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
