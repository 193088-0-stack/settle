"""Tests for scripts/demo-paypal.py: the fake mode plays the flow end to end; --sandbox refuses without credentials.
No network. Run from the repo root:  python3 -m unittest discover -s tests -v
"""
import importlib.util
import io
import re
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rails.fake_paypal import FakeSandbox  # noqa: E402
from rails.paypal import PayPalRail  # noqa: E402


def load():
    spec = importlib.util.spec_from_file_location("demo_paypal", ROOT / "scripts" / "demo-paypal.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run(args, mod=None):
    mod = mod or load()
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = mod.main(args) if not isinstance(args, tuple) else mod.main(args[0], rail_factory=args[1])
    return code, out.getvalue(), err.getvalue()


class DemoTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.db = str(Path(self.dir.name) / "settle.db")

    def tearDown(self):
        self.dir.cleanup()

    def earns(self):
        con = sqlite3.connect(self.db)
        try:
            return con.execute("SELECT concept, amount_cents FROM ledger WHERE kind = 'earn' AND is_seed = 0").fetchall()
        finally:
            con.close()

    def test_fake_mode_books_the_payment_once_and_the_sync_books_nothing_more(self):
        code, out, err = run(["--db", self.db])
        self.assertEqual((code, err), (0, ""))
        rows = self.earns()
        self.assertEqual(len(rows), 1)                                   # webhook delivered twice, one booking
        self.assertTrue(rows[0][0].startswith("recovery_INV-"))
        self.assertIn("-> duplicate, ledger +$0.00", out)                         # the replay
        self.assertIn("the fake answers FAILURE) -> rejected, ledger +$0.00", out)
        self.assertRegex(out, r"re-read \d+ open invoices .*booked \$0\.00 more; errors 0")   # what the sync measures
        self.assertIn(self.db, out.splitlines()[-2])                     # prints where the DB is

    def test_every_seeded_debtor_email_ends_on_the_reserved_domain(self):
        run(["--db", self.db])
        con = sqlite3.connect(self.db)
        emails = [r[0] for r in con.execute("SELECT contact_email FROM debtors")]
        con.close()
        self.assertTrue(emails and all(e.endswith("@example.com") for e in emails), emails)

    def test_sandbox_aborts_before_any_call_if_a_debtor_to_touch_is_not_on_the_reserved_domain(self):
        mod, fake = load(), FakeSandbox()
        mod.paypal_credentials = lambda: ("id", "key")
        mod.use_reserved_emails = lambda con: None                      # the seed's own addresses stay
        code, out, err = run((["--db", self.db, "--sandbox"], lambda i, s: PayPalRail(i, s, transport=fake)), mod)
        self.assertEqual((code, fake.calls), (2, []))
        self.assertIn("outside @example.com", err)

    def test_the_note_model_is_opt_in_with_ai(self):
        mod, fake = load(), FakeSandbox()
        mod.paypal_credentials, mod.anthropic_key = (lambda: ("id", "key")), (lambda: "an-anthropic-key")
        mod.Claude = lambda key: self.fail("a model client was built without --ai")
        self.assertEqual(run((["--db", self.db, "--sandbox"], lambda i, s: PayPalRail(i, s, transport=fake)), mod)[0], 0)
        mod.anthropic_key = lambda: None                                # --ai without a key, and --ai on the fake: refuse
        self.assertEqual(run((["--db", self.db + "2", "--sandbox", "--ai"], lambda *a: self.fail("no rail")), mod)[0], 2)
        self.assertEqual(run(["--db", self.db + "3", "--ai"])[0], 2)

    def test_it_refuses_an_existing_db(self):
        Path(self.db).touch()
        self.assertEqual(run(["--db", self.db])[0], 2)

    def test_sandbox_without_credentials_exits_2_and_says_why(self):
        mod = load()
        mod.paypal_credentials = lambda: None
        made = []
        code, out, err = run((["--db", self.db, "--sandbox"], lambda *a: made.append(a)), mod)
        self.assertEqual((code, made, out, Path(self.db).exists()), (2, [], "", False))
        self.assertIn("PAYPAL_CLIENT_ID", err)

    def test_sandbox_with_credentials_sends_the_first_touches_and_books_nothing(self):
        mod, fake = load(), FakeSandbox()
        mod.paypal_credentials, mod.anthropic_key = (lambda: ("id", "key")), (lambda: None)
        code, out, err = run((["--db", self.db, "--sandbox"], lambda i, s: PayPalRail(i, s, transport=fake)), mod)
        self.assertEqual((code, self.earns()), (0, []))
        self.assertEqual(len([p for m, p in fake.paths() if p.endswith("/send")]), 4)
        self.assertEqual(re.findall(r"^\[(\d)\]", out, re.M), ["0", "1", "2", "3"])   # no simulated clock, no simulated payment


if __name__ == "__main__":
    unittest.main()
