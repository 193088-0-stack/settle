"""Tests for scripts/paypal-plan.py --execute (sync before the plan) and scripts/paypal-handoff.py. No network.
Run from the repo root:  python3 -m unittest discover -s tests -v
"""
import importlib.util
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from rails.decide import execute  # noqa: E402
from rails.paypal import PayPalRail  # noqa: E402
from test_paypal_sync import FakeBook, add_invoice, make_db, pp  # noqa: E402


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class PlanCliTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = str(Path(self.dir.name) / "settle.db")

    def tearDown(self):
        self.dir.cleanup()

    def test_execute_refuses_before_opening_the_db(self):
        cli = load("paypal-plan")
        cli.credentials = lambda: None
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            code = cli.main(["--db", self.path, "--execute"], rail_factory=lambda *a: self.fail("no rail"))
        self.assertEqual((code, Path(self.path).exists()), (2, False))

    def test_execute_books_what_paypal_already_has_before_planning(self):
        # Ayanami's review of 6a3acd0, case A: paid on PayPal, nobody ran the sync. --execute syncs first: no touch.
        con = make_db(self.path)
        con.execute("UPDATE debtors SET contact_phone = '+5255****0000'")
        add_invoice(con, "INV-1", "INV2-AAAA")
        con.execute("INSERT INTO attempts (ts, invoice_id, debtor_id, channel, metadata_json) VALUES (?, 'INV-1',"
                    " 'DBT-1', 'email', '{\"rail\": \"paypal\", \"action\": \"paypal_send\"}')",
                    ((datetime.now(timezone.utc) - timedelta(days=8)).isoformat(),))
        con.close()
        fake = FakeBook([pp("INV2-AAAA", "INV-1")])
        cli = load("paypal-plan")
        cli.credentials, cli.anthropic_key = (lambda: ("id", "secret")), (lambda: None)
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["--db", self.path, "--execute", "--budget-cents", "240"],
                            rail_factory=lambda i, s: PayPalRail(i, s, transport=fake))
        first = json.loads(out.getvalue().splitlines()[0])
        self.assertEqual((code, first["sync_before_plan"]["booked_cents"]), (0, 48000))
        self.assertEqual([m for m, p in fake.calls if p != "/v1/oauth2/token"], ["GET"])   # no remind, no handoff
        con = sqlite3.connect(self.path)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM attempts WHERE json_extract(metadata_json, '$.rail')"
                                     " = 'handoff'").fetchone()[0], 0)


def handed_off(path):
    con = make_db(path)
    con.execute("UPDATE debtors SET contact_phone = '+5255****0000'")
    add_invoice(con, "INV-1", "INV2-AAAA")
    fake = FakeBook([pp("INV2-AAAA", "INV-1", "SENT", None)])
    out = execute(PayPalRail("id", "secret", transport=fake), con, {"action": "voz", "invoice_id": "INV-1"}, "",
                  datetime.now(timezone.utc))
    return con, out["attempt_id"]


class HandoffCliTests(unittest.TestCase):
    def test_not_done_closes_the_handoff_as_not_placed(self):
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / "settle.db")
            con, att = handed_off(path)
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(load("paypal-handoff").main(["--db", path, "--attempt", str(att), "--not-done"]), 0)
            self.assertEqual(json.loads(buf.getvalue())["handoff"], "not_done")
            self.assertEqual(con.execute("SELECT outcome FROM attempts WHERE id = ?", (att,)).fetchone()[0], "not_placed")
            con.close()

    def test_the_skill_confirms_once(self):
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / "settle.db")
            con, att = handed_off(path)
            out = {"attempt_id": att}
            cli = load("paypal-handoff")
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(cli.main(["--db", path, "--attempt", str(out["attempt_id"]), "--done"]), 0)
            self.assertEqual(json.loads(buf.getvalue())["handoff"], "done")
            with redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(["--db", path, "--attempt", str(out["attempt_id"]), "--not-done"]), 1)
            meta = json.loads(con.execute("SELECT metadata_json FROM attempts WHERE id = ?",
                                          (out["attempt_id"],)).fetchone()[0])
            self.assertEqual(meta["handoff"], "done")
            con.close()


if __name__ == "__main__":
    unittest.main()
