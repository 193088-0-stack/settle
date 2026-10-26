"""Tests for app/paypal_view.py and GET /api/paypal: the dashboard shows what the demo left in the DB.
Run from the repo root:  python3 -m unittest discover -s tests -v
"""
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "app"))

from paypal_view import snapshot  # noqa: E402
from test_demo_paypal import run  # noqa: E402


class PayPalViewTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.db = str(Path(self.dir.name) / "settle.db")
        self.assertEqual(run(["--db", self.db])[0], 0)

    def tearDown(self):
        self.dir.cleanup()

    def test_snapshot_of_the_demo(self):
        con = sqlite3.connect(self.db)
        s = snapshot(con)
        con.close()
        by = {i["invoice_id"]: i for i in s["invoices"]}
        self.assertEqual((by["INV-0121"]["state"], by["INV-0120"]["state"], by["INV-0124"]["state"]),
                         ("paid", "sent", "open"))
        self.assertEqual((by["INV-0120"]["decision"]["action"], by["INV-0124"]["decision"]["action"]),
                         ("sms", "blocked"))
        self.assertGreater(by["INV-0120"]["decision"]["ev_usd"], 0)
        self.assertEqual((s["paid_usd"], s["loss_avoided_usd"]), (4800.0, 0.08))

    def test_draft_is_a_stored_paypal_id_not_yet_sent(self):
        con = sqlite3.connect(self.db)
        con.execute("UPDATE invoices SET metadata_json = '{\"paypal_invoice_id\":\"INV2-X\"}' WHERE id = 'INV-0120'")
        con.commit()
        self.assertEqual(next(i for i in snapshot(con)["invoices"] if i["invoice_id"] == "INV-0120")["state"], "draft")
        con.close()

    def test_the_sidecar_serves_it_and_the_dashboard_page_without_stripe(self):
        try:
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("fastapi/httpx not installed")
        sys.modules["stripe"] = None   # an import of stripe now raises ImportError, as on a box without it
        os.environ["SETTLE_DB"], os.environ["SETTLE_STATIC"] = self.db, str(Path(self.dir.name) / "static")
        try:
            sys.modules.pop("sidecar", None)
            import sidecar
            with TestClient(sidecar.app) as c:
                api, page = c.get("/api/paypal"), c.get("/")
            self.assertEqual(api.status_code, 200)
            self.assertEqual(api.json()["paid_usd"], 4800.0)
            self.assertIn("/api/paypal", page.text)
        finally:
            sys.modules.pop("stripe", None)
            sys.modules.pop("sidecar", None)
            for k in ("SETTLE_DB", "SETTLE_STATIC"):
                os.environ.pop(k, None)


if __name__ == "__main__":
    unittest.main()
