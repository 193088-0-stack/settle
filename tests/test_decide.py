"""Tests for rails/decide.py. No network: the fake transport of test_paypal_rail plays the sandbox.
Run from the repo root:  python3 -m unittest discover -s tests -v
"""
import json
import re
from decimal import Decimal
import socket
import sqlite3
import sys
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from rails import decide  # noqa: E402
from rails.decide import confirm_handoff, execute, p_pay, paypal_fee_cents, plan, record, resolve_attempts  # noqa: E402
from rails import paypal  # noqa: E402
from rails.paypal import AWAITING, Blocked, NotAwaiting, PayPalRail, RailError, book_payment, still_awaited, sync_paid  # noqa: E402
from test_paypal_rail import NOTE, FakePayPal  # noqa: E402

NOW = datetime(2026, 10, 14, 14, 0, tzinfo=timezone.utc)
OLD = "2026-08-01T12:00:00+00:00"


def db():
    con = sqlite3.connect(":memory:", isolation_level=None)
    con.executescript((ROOT / "app" / "schema.sql").read_text())
    con.execute("INSERT INTO pymes (id, name) VALUES ('PYME-ACME', 'Acme')")
    return con


def debtor(con, did, consent=1, opt_out=0, email="pagos@deudor.example", phone="+5255****0000"):
    con.execute("INSERT INTO debtors (id, pyme_id, name, contact_email, contact_phone, consent, opt_out)"
                " VALUES (?, 'PYME-ACME', ?, ?, ?, ?, ?)", (did, f"Deudor {did}", email, phone, consent, opt_out))


def invoice(con, iid, did, cents, sent=False):
    meta = {"paypal_invoice_id": "INV2-AAAA-BBBB-CCCC-DDDD", "paypal_sent": True} if sent else {}
    con.execute("INSERT INTO invoices (id, pyme_id, debtor_id, amount_cents, due_date, metadata_json)"
                " VALUES (?, 'PYME-ACME', ?, ?, '2026-09-01', ?)", (iid, did, cents, json.dumps(meta)))


def history(con, did, channel, n, paid):
    for i in range(n):
        con.execute("INSERT INTO attempts (ts, debtor_id, channel, outcome, cost_cents) VALUES (?, ?, ?, ?, 0)",
                    (OLD, did, channel, "paid" if i < paid else "no_answer"))


def by_id(decisions):
    return {d["invoice_id"]: d for d in decisions}


def opt(d, action):
    return next(o for o in d["options"] if o["action"] == action)


class FeeTests(unittest.TestCase):
    def test_fee_matches_paypal_published_invoicing_table(self):
        self.assertEqual(paypal_fee_cents(48000), 1675 + 49)                       # 3.49% + 0.49 USD
        self.assertEqual(paypal_fee_cents(48000, "card"), 1435 + 49)               # 2.99% + 0.49 USD
        self.assertEqual(paypal_fee_cents(48000, "pay_later"), 2395 + 49)          # 4.99% + 0.49 USD
        self.assertEqual(paypal_fee_cents(48000, "ach"), 480)                      # 1%, no fixed fee
        self.assertEqual(paypal_fee_cents(200000, "ach"), 1000)                    # capped at $10.00
        self.assertEqual(paypal_fee_cents(48000, international=True), 1675 + 720 + 49)   # +1.50%
        self.assertEqual(paypal_fee_cents(0), 0)


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.con = db()

    def test_first_touch_is_the_paypal_invoice_even_without_data(self):
        debtor(self.con, "D1")
        invoice(self.con, "INV-1", "D1", 48000)
        d = plan(self.con, NOW)[0]
        self.assertEqual(d["action"], "paypal_send")
        self.assertEqual([o["action"] for o in d["options"]], ["paypal_send"])

    def test_no_data_no_spend(self):
        debtor(self.con, "D1")
        invoice(self.con, "INV-1", "D1", 48000, sent=True)
        history(self.con, "D1", "voz", 4, 4)                                         # 4 < MIN_N resolved attempts
        d = plan(self.con, NOW, budget_cents=10_000)[0]
        self.assertEqual(d["action"], "paypal_remind")
        self.assertEqual(opt(d, "voz")["why"], "no_data(n=4<5)")
        self.assertEqual(opt(d, "sms")["why"], "no_data(n=0<5)")

    def test_readme_case_a_voice_call_on_a_40_dollar_invoice_is_refused(self):
        debtor(self.con, "SOL")
        invoice(self.con, "INV-0125", "SOL", 4000, sent=True)
        history(self.con, "SOL", "voz", 50, 1)
        history(self.con, "SOL", "sms", 50, 1)
        history(self.con, "SOL", "email", 50, 2)
        d = plan(self.con, NOW, budget_cents=10_000)[0]
        self.assertEqual(d["fee_cents"], 140 + 49)
        self.assertEqual(opt(d, "voz")["ev_cents"], -43.78)                         # 0.02 x 38.11 - 1.20
        self.assertEqual(d["refused"], [{"action": "voz", "expected_loss_cents": 43.78}])
        self.assertEqual(opt(d, "sms")["why"], "free_touch_better")                  # 68.22 < 152.44
        self.assertEqual((d["action"], d["ev_cents"]), ("paypal_remind", 152.44))

    def test_a_paid_touch_needs_budget(self):
        debtor(self.con, "D1")
        invoice(self.con, "INV-1", "D1", 48000, sent=True)
        history(self.con, "D1", "voz", 20, 5)
        history(self.con, "D1", "email", 20, 1)
        self.assertEqual(plan(self.con, NOW, budget_cents=0)[0]["action"], "paypal_remind")
        self.assertEqual(opt(plan(self.con, NOW, budget_cents=0)[0], "voz")["why"], "over_budget")
        d = plan(self.con, NOW, budget_cents=120)[0]
        self.assertEqual((d["action"], d["ev_cents"]), ("voz", 11449.0))           # 0.25 x 462.76 - 1.20

    def test_budget_goes_to_the_larger_gain_per_cent(self):
        for did, iid, cents in (("D1", "INV-1", 48000), ("D2", "INV-2", 12000)):
            debtor(self.con, did)
            invoice(self.con, iid, did, cents, sent=True)
            history(self.con, did, "voz", 20, 5)
            history(self.con, did, "email", 20, 1)
        ds = by_id(plan(self.con, NOW, budget_cents=120))
        self.assertEqual(ds["INV-1"]["action"], "voz")
        self.assertEqual(ds["INV-2"]["action"], "paypal_remind")
        self.assertEqual(opt(ds["INV-2"], "voz")["why"], "over_budget")

    def test_with_enough_budget_the_higher_ev_wins_not_the_better_ratio(self):
        debtor(self.con, "D1")
        invoice(self.con, "INV-1", "D1", 48000, sent=True)
        history(self.con, "D1", "voz", 20, 5)                                         # EV 114.49 for $1.20
        history(self.con, "D1", "sms", 20, 2)                                         # EV 46.20 for $0.08
        history(self.con, "D1", "email", 20, 1)                                       # EV 23.14 for free
        d = plan(self.con, NOW, budget_cents=100)[0]
        self.assertEqual((d["action"], opt(d, "voz")["why"]), ("sms", "over_budget"))
        d = plan(self.con, NOW, budget_cents=200)[0]
        self.assertEqual((d["action"], d["ev_cents"], opt(d, "sms")["why"]), ("voz", 11449.0, "lower_ev"))

    def test_guardrails_block_before_any_option_is_priced(self):
        debtor(self.con, "OUT", opt_out=1)
        debtor(self.con, "NOC", consent=0)
        debtor(self.con, "NOM", email=None)
        for did in ("OUT", "NOC", "NOM"):
            invoice(self.con, f"INV-{did}", did, 48000, sent=True)
        ds = by_id(plan(self.con, NOW, budget_cents=10_000))
        self.assertEqual(ds["INV-OUT"]["reason"], "debtor_opted_out")
        self.assertEqual(ds["INV-NOC"]["reason"], "debtor_consent_missing")
        self.assertEqual(ds["INV-NOM"]["reason"], "contact_email_missing")
        self.assertTrue(all(d["action"] == "blocked" and d["options"] == [] for d in ds.values()))

    def test_an_invoice_smaller_than_paypal_fee_is_skipped(self):
        debtor(self.con, "D1")
        invoice(self.con, "INV-1", "D1", 50)                                         # fee 2 + 49 = 51 cents
        self.assertEqual((plan(self.con, NOW)[0]["action"], plan(self.con, NOW)[0]["reason"]),
                         ("skip", "paypal_fee_exceeds_due"))

    def test_cadence_waits_then_acts(self):
        debtor(self.con, "D1")
        invoice(self.con, "INV-1", "D1", 48000, sent=True)
        self.con.execute("INSERT INTO attempts (ts, invoice_id, debtor_id, channel) VALUES (?, 'INV-1', 'D1', 'email')",
                         ((NOW - timedelta(days=3)).isoformat(),))
        self.assertEqual(plan(self.con, NOW)[0]["action"], "wait")
        self.assertEqual(plan(self.con, NOW + timedelta(days=5))[0]["action"], "paypal_remind")

    def test_a_partial_payment_lowers_what_is_due(self):
        debtor(self.con, "D1")
        invoice(self.con, "INV-1", "D1", 48000, sent=True)
        book_payment(self.con, {"id": "INV2-X", "status": "PARTIALLY_PAID", "detail": {"reference": "INV-1"},
                                "payments": {"paid_amount": {"currency_code": "USD", "value": "200.00"}}})
        d = plan(self.con, NOW)[0]
        self.assertEqual((d["due_cents"], d["fee_cents"]), (28000, paypal_fee_cents(28000)))

    def test_plan_is_a_pure_read(self):
        debtor(self.con, "D1")
        invoice(self.con, "INV-1", "D1", 48000)
        before = self.con.total_changes
        plan(self.con, NOW, budget_cents=500)
        self.assertEqual(self.con.total_changes, before)

    def test_no_phone_means_no_sms_or_call(self):
        debtor(self.con, "D1", phone=None)
        invoice(self.con, "INV-1", "D1", 48000, sent=True)
        history(self.con, "D1", "voz", 20, 10)
        d = plan(self.con, NOW, budget_cents=10_000)[0]
        self.assertEqual((opt(d, "voz")["why"], opt(d, "sms")["why"], d["action"]),
                         ("no_phone", "no_phone", "paypal_remind"))


class AllocationTests(unittest.TestCase):
    """The budget allocation must equal a brute-force search over every combination (it claims to be exact)."""

    def test_matches_brute_force_on_random_instances(self):
        import itertools
        import random
        rnd = random.Random(20261014)
        for _ in range(300):
            pending = []
            for i in range(rnd.randint(1, 4)):
                opts = [{"action": "paypal_remind", "cost_cents": 0, "eligible": rnd.random() < 0.8,
                         "ev_cents": rnd.choice([None, round(rnd.uniform(0, 300), 2)]), "why": None}]
                for a, c in (("sms", 8), ("voz", 120)):
                    opts.append({"action": a, "cost_cents": c, "eligible": rnd.random() < 0.8,
                                 "ev_cents": round(rnd.uniform(-50, 400), 2), "why": None})
                pending.append({"invoice_id": f"I{i}", "options": opts, "action": None})
            budget = rnd.choice([0, 8, 100, 120, 128, 240, 250, 500])
            skip = {"cost_cents": 0, "ev_cents": 0}
            menus = [[o for o in d["options"] if o["eligible"]] + [skip] for d in pending]
            brute = max(sum(round((o["ev_cents"] or 0) * 100) for o in combo)
                        for combo in itertools.product(*menus) if sum(o["cost_cents"] for o in combo) <= budget)
            decide._allocate(pending, budget)
            chosen = [skip if d["action"] == "skip" else next(o for o in d["options"] if o["action"] == d["action"])
                      for d in pending]
            self.assertLessEqual(sum(o["cost_cents"] for o in chosen), budget)
            self.assertEqual(sum(round((o["ev_cents"] or 0) * 100) for o in chosen), brute)
            self.assertTrue(all(o is skip or o["eligible"] for o in chosen))

    def test_ties_go_to_the_cheaper_touch_and_free_beats_skip(self):
        def menu(*opts):
            return {"invoice_id": "I", "action": None, "options": [
                {"action": a, "cost_cents": c, "eligible": True, "ev_cents": ev, "why": None} for a, c, ev in opts]}
        d = menu(("paypal_remind", 0, 50.0), ("sms", 8, 50.0))
        decide._allocate([d], 100)
        self.assertEqual(d["action"], "paypal_remind")
        d = menu(("sms", 8, 50.0), ("voz", 120, 50.0))
        decide._allocate([d], 500)
        self.assertEqual(d["action"], "sms")
        d = menu(("paypal_send", 0, None))
        decide._allocate([d], 0)
        self.assertEqual(d["action"], "paypal_send")
        d = menu(("voz", 120, 30.0))
        decide._allocate([d], 100)
        self.assertEqual((d["action"], d["options"][0]["why"]), ("skip", "over_budget"))


def awaiting(fake, ref="INV-1", status="SENT"):
    """The PayPal invoice our tests sent: it points back to Settle's INV-1 and PayPal awaits the payer."""
    fake.invoice["detail"]["reference"], fake.invoice["status"] = ref, status
    return fake


class ExecuteTests(unittest.TestCase):
    def setUp(self):
        self.con = db()
        self.fake = awaiting(FakePayPal())
        self.rail = PayPalRail("cid", "secret", transport=self.fake)
        debtor(self.con, "D1")

    def meta(self, iid="INV-1"):
        return json.loads(self.con.execute("SELECT metadata_json FROM invoices WHERE id = ?", (iid,)).fetchone()[0])

    def test_send_creates_sends_and_logs_an_open_attempt(self):
        invoice(self.con, "INV-1", "D1", 48000)
        out = execute(self.rail, self.con, plan(self.con, NOW)[0], NOTE, NOW)
        self.assertEqual(out["status"], "done")
        self.assertEqual([p for p in self.fake.paths() if p[1] != "/v1/oauth2/token"],
                         [("POST", "/v2/invoicing/invoices"),
                          ("POST", "/v2/invoicing/invoices/INV2-AAAA-BBBB-CCCC-DDDD/send")])
        self.assertEqual(self.meta(), {"paypal_invoice_id": "INV2-AAAA-BBBB-CCCC-DDDD", "paypal_sent": True})
        self.assertEqual(self.con.execute("SELECT pay_link_url FROM invoices WHERE id = 'INV-1'").fetchone()[0],
                         "https://www.sandbox.paypal.com/invoice/p/#X")    # the payer's link is /send's href
        self.assertEqual(self.con.execute("SELECT channel, outcome, cost_cents FROM attempts").fetchall(),
                         [("email", None, 0)])
        self.assertEqual(plan(self.con, NOW)[0]["action"], "wait")                  # cadence starts now

    def test_unclaim_deletes_only_a_touch_still_pending(self):
        # UNCLAIM runs when the POST failed. Its WHERE clause is the belt: a touch already marked real (its POST went
        # out) survives it whatever id reaches it; only a touch still pending goes.
        invoice(self.con, "INV-1", "D1", 48000, sent=True)
        execute(self.rail, self.con, plan(self.con, NOW)[0], NOTE, NOW)
        real_id = self.con.execute("SELECT id FROM attempts").fetchone()[0]
        self.con.execute(decide.UNCLAIM, (real_id,))
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM attempts WHERE id = ?", (real_id,)).fetchone()[0], 1)
        pending_id = self.con.execute(
            "INSERT INTO attempts (ts, invoice_id, debtor_id, channel, cost_cents, metadata_json)"
            " VALUES (?, 'INV-1', 'D1', 'email', 0, ?)",
            (NOW.isoformat(), json.dumps({"rail": "paypal", "action": "paypal_remind", "claim": "pending"}))).lastrowid
        self.con.execute(decide.UNCLAIM, (pending_id,))
        self.assertEqual(self.con.execute("SELECT id FROM attempts").fetchall(), [(real_id,)])

    def test_a_failed_send_reuses_the_draft(self):
        invoice(self.con, "INV-1", "D1", 48000)
        self.fake.invoice["status"] = "DRAFT"               # PayPal leaves DRAFT only through a good /send
        real = self.fake.__call__

        def flaky(method, url, headers, body):
            if url.endswith("/send") and not getattr(flaky, "done", False):
                flaky.done = True
                return 422, b"{}"                       # a definite refusal: no email, the touch goes (H1)
            return real(method, url, headers, body)
        rail = PayPalRail("cid", "secret", transport=flaky)
        d = plan(self.con, NOW)[0]
        with self.assertRaises(RailError):
            execute(rail, self.con, d, NOTE, NOW)
        self.assertEqual(self.meta(), {"paypal_invoice_id": "INV2-AAAA-BBBB-CCCC-DDDD"})
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)
        self.assertEqual(execute(rail, self.con, plan(self.con, NOW)[0], NOTE, NOW)["status"], "done")
        self.assertEqual([p for p in self.fake.paths() if p[1] != "/v1/oauth2/token"],
                         [("POST", "/v2/invoicing/invoices"),                       # one draft, then: still a draft?
                          ("GET", "/v2/invoicing/invoices/INV2-AAAA-BBBB-CCCC-DDDD"),
                          ("POST", "/v2/invoicing/invoices/INV2-AAAA-BBBB-CCCC-DDDD/send")])
        self.assertTrue(self.meta()["paypal_sent"])

    def test_after_the_cadence_a_lost_send_is_settled_by_a_get_not_sent_again(self):
        # The limit R3 left: the POST /send went out, the last write failed, the pending touch held the cadence 7
        # days, and now plan offers the send again on an invoice PayPal already has as SENT. A GET of the stored
        # draft settles it: paypal_sent is set from what PayPal says, no second /send, no new touch (the pending one
        # stays and ends not_placed), and paypal-sync sees the invoice again.
        invoice(self.con, "INV-1", "D1", 48000)
        self.fake.invoice["status"] = "DRAFT"
        d = plan(self.con, NOW)[0]
        with self._last_write_fails(), self.assertRaises(sqlite3.OperationalError):
            execute(self.rail, self.con, dict(d), NOTE, NOW)
        self._age_the_claim()
        self.assertEqual(self.fake.invoice["status"], "SENT")
        self.assertEqual(sync_paid(self.rail, self.con), [])                      # skipped while paypal_sent is unset
        later = NOW + timedelta(days=7)
        d = plan(self.con, later)[0]
        self.assertEqual(d["action"], "paypal_send")
        self.assertEqual(execute(self.rail, self.con, d, NOTE, later),
                         {"status": "already_sent", "action": "paypal_send", "paypal_invoice_id": "INV2-AAAA-BBBB-CCCC-DDDD"})
        self.assertEqual([p for p in self.fake.paths() if p[1] != "/v1/oauth2/token"],
                         [("POST", "/v2/invoicing/invoices"),
                          ("POST", "/v2/invoicing/invoices/INV2-AAAA-BBBB-CCCC-DDDD/send"),
                          ("GET", "/v2/invoicing/invoices/INV2-AAAA-BBBB-CCCC-DDDD")])
        self.assertEqual(self.meta(), {"paypal_invoice_id": "INV2-AAAA-BBBB-CCCC-DDDD", "paypal_sent": True})
        self.assertEqual(self.con.execute("SELECT ts, json_extract(metadata_json, '$.claim') FROM attempts").fetchall(),
                         [(NOW.isoformat(), "pending")])                          # only the first run's touch
        self.assertEqual([r["status"] for r in sync_paid(self.rail, self.con)], ["not_booked"])
        self.assertEqual(plan(self.con, later + timedelta(minutes=1))[0]["action"], "paypal_remind")

    def test_a_stored_draft_that_does_not_point_back_is_not_sent(self):
        invoice(self.con, "INV-1", "D1", 48000)
        self.con.execute("UPDATE invoices SET metadata_json = ? WHERE id = 'INV-1'",
                         (json.dumps({"paypal_invoice_id": "INV2-OTHER"}),))
        with self.assertRaisesRegex(RailError, "does not point back"):
            execute(self.rail, self.con, plan(self.con, NOW)[0], NOTE, NOW)
        self.assertEqual([p for p in self.fake.paths() if p[0] == "POST" and "/invoicing/" in p[1]], [])
        self.assertEqual(self.meta(), {"paypal_invoice_id": "INV2-OTHER"})
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)

    def test_a_stored_draft_with_another_reference_is_not_sent(self):
        # Same PayPal id, but PayPal says the invoice belongs to another Settle invoice: points_back is false
        # by its reference half, so no GET-based settle and no POST.
        invoice(self.con, "INV-1", "D1", 48000)
        self.con.execute("UPDATE invoices SET metadata_json = ? WHERE id = 'INV-1'",
                         (json.dumps({"paypal_invoice_id": "INV2-AAAA-BBBB-CCCC-DDDD"}),))
        self.fake.invoice["detail"]["reference"] = "INV-OTHER"
        with self.assertRaisesRegex(RailError, "does not point back"):
            execute(self.rail, self.con, plan(self.con, NOW)[0], NOTE, NOW)
        self.assertEqual([p for p in self.fake.paths() if p[0] == "POST" and "/invoicing/" in p[1]], [])
        self.assertNotIn("paypal_sent", self.meta())
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)

    def test_two_overlapping_runs_send_one_paypal_invoice(self):
        # Ayanami's review of 9f42d80 (1): a second --execute with the same plan runs while this one creates the
        # draft. Without a claim under the write lock both create and send: two invoices for one debt.
        invoice(self.con, "INV-1", "D1", 48000)
        d = plan(self.con, NOW)[0]
        rival_fake = awaiting(FakePayPal())
        real = self.fake.__call__

        def rival_runs_during_create(method, url, headers, body):
            if url.endswith("/v2/invoicing/invoices") and not getattr(rival_runs_during_create, "done", False):
                rival_runs_during_create.done = True
                with self.assertRaises(RailError):
                    execute(PayPalRail("cid", "secret", transport=rival_fake), self.con, dict(d), NOTE, NOW)
            return real(method, url, headers, body)
        execute(PayPalRail("cid", "secret", transport=rival_runs_during_create), self.con, d, NOTE, NOW)
        posts = [p for f in (self.fake, rival_fake) for p in f.paths() if p[0] == "POST" and "/invoicing/" in p[1]]
        self.assertEqual(posts, [("POST", "/v2/invoicing/invoices"),
                                 ("POST", "/v2/invoicing/invoices/INV2-AAAA-BBBB-CCCC-DDDD/send")])
        self.assertEqual(self.meta(), {"paypal_invoice_id": "INV2-AAAA-BBBB-CCCC-DDDD", "paypal_sent": True})

    def test_a_send_claim_left_by_a_dead_run_stops_then_expires(self):
        invoice(self.con, "INV-1", "D1", 48000)
        d = plan(self.con, NOW)[0]
        for age, stops in ((timedelta(minutes=1), True), (decide.SEND_CLAIM_TTL + timedelta(minutes=1), False)):
            at = (datetime.now(timezone.utc) - age).isoformat()
            self.con.execute("UPDATE invoices SET metadata_json = ? WHERE id = 'INV-1'",
                             (json.dumps({"paypal_claim": at}),))
            if stops:
                with self.assertRaisesRegex(RailError, "another run claimed this invoice at " + re.escape(at)):
                    execute(self.rail, self.con, d, NOTE, NOW)
                self.assertEqual(self.fake.calls, [])
            else:
                self.assertEqual(execute(self.rail, self.con, d, NOTE, NOW)["status"], "done")
        self.assertEqual(self.meta(), {"paypal_invoice_id": "INV2-AAAA-BBBB-CCCC-DDDD", "paypal_sent": True})

    def test_two_overlapping_runs_send_one_reminder(self):
        invoice(self.con, "INV-1", "D1", 48000, sent=True)
        d = plan(self.con, NOW)[0]
        self.assertEqual(d["action"], "paypal_remind")
        rival_fake = awaiting(FakePayPal())
        real = self.fake.__call__

        def rival_runs_during_get(method, url, headers, body):
            if method == "GET" and not getattr(rival_runs_during_get, "done", False):
                rival_runs_during_get.done = True
                with self.assertRaises(RailError):
                    execute(PayPalRail("cid", "secret", transport=rival_fake), self.con, dict(d), NOTE, NOW)
            return real(method, url, headers, body)
        execute(PayPalRail("cid", "secret", transport=rival_runs_during_get), self.con, d, NOTE, NOW)
        self.assertEqual(self.meta(), {"paypal_invoice_id": "INV2-AAAA-BBBB-CCCC-DDDD", "paypal_sent": True})
        reminds = [p for f in (self.fake, rival_fake) for p in f.paths() if p[1].endswith("/remind")]
        self.assertEqual(len(reminds), 1)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM attempts WHERE invoice_id = 'INV-1'").fetchone()[0], 1)

    def test_the_claim_reads_cadence_and_sent_again_under_the_lock(self):
        # A rival run passed execute()'s first checks, then this one finished (touch written, claim released) before
        # the rival claimed: only the reads under the lock stop it.
        invoice(self.con, "INV-1", "D1", 48000, sent=True)
        self.con.execute("INSERT INTO attempts (ts, invoice_id, debtor_id, channel) VALUES (?, 'INV-1', 'D1', 'email')",
                         (NOW.isoformat(),))
        with self.assertRaisesRegex(RailError, "cadence"):
            decide._claim(self.con, "INV-1", "paypal_remind", NOW)
        with self.assertRaisesRegex(RailError, "already sent"):
            decide._claim(self.con, "INV-1", "paypal_send", NOW)
        self.assertNotIn("paypal_claim", self.meta())

    def test_a_failed_reminder_releases_the_claim(self):
        # PayPal refuses /remind (a 4xx), or no longer awaits payment: the claim must go with the error, or the next
        # run (a retry, or paypal-sync's turn) is stopped for SEND_CLAIM_TTL by a run that is not alive. A 5xx or a
        # lost answer is not a refusal: test_an_emailing_post_without_a_definite_answer_holds_the_cadence.
        invoice(self.con, "INV-1", "D1", 48000, sent=True)
        d = plan(self.con, NOW)[0]
        real = self.fake.__call__

        def flaky(method, url, headers, body):
            return (422, b"{}") if url.endswith("/remind") else real(method, url, headers, body)
        with self.assertRaisesRegex(RailError, "HTTP 422"):
            execute(PayPalRail("cid", "secret", transport=flaky), self.con, dict(d), NOTE, NOW)
        self.assertEqual(self.meta(), {"paypal_invoice_id": "INV2-AAAA-BBBB-CCCC-DDDD", "paypal_sent": True})
        self.fake.invoice["status"] = "PAID"
        with self.assertRaises(NotAwaiting):
            execute(self.rail, self.con, dict(d), NOTE, NOW)
        self.assertEqual(self.meta(), {"paypal_invoice_id": "INV2-AAAA-BBBB-CCCC-DDDD", "paypal_sent": True})
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM attempts WHERE invoice_id = 'INV-1'").fetchone()[0], 0)
        self.fake.invoice["status"] = "SENT"
        self.assertEqual(execute(self.rail, self.con, dict(d), NOTE, NOW)["status"], "done")   # a retry goes through

    def _lost(self, endpoint, answer=None):
        """A transport where PayPal processes the first call to `endpoint` (the fake records it and changes state) and
        then its answer is lost (socket.timeout), or comes back as `answer` (status, body) instead."""
        real = self.fake.__call__

        def transport(method, url, headers, body):
            out = real(method, url, headers, body)
            if url.endswith(endpoint) and not getattr(transport, "done", False):
                transport.done = True
                if answer is None:
                    raise socket.timeout("timed out")
                return answer
            return out
        return PayPalRail("cid", "secret", transport=transport)

    def _posts(self, *ends):
        return [p[1].rsplit("/", 1)[1] for p in self.fake.paths() if p[0] == "POST" and p[1].endswith(ends)]

    def _touches(self):
        return [(ts, json.loads(m).get("claim", "real")) for ts, m in
                self.con.execute("SELECT ts, metadata_json FROM attempts WHERE invoice_id = 'INV-1' ORDER BY id")]

    def test_an_emailing_post_without_a_definite_answer_holds_the_cadence(self):
        # Asuka's review of R1-R4, H1. PayPal processed the /remind or the /send, but no definite answer came back (a
        # timeout, a 5xx, a 200 where 204 is the answer). Before, the except deleted the touch and the next run, a
        # minute later, emailed the debtor again (2 reminders; or a send and then a reminder). Now the claim goes and
        # the touch stays pending: the debtor gets one email, and that touch is never credited.
        cases = (("paypal_remind", "/remind", None), ("paypal_remind", "/remind", (500, b"{}")),
                 ("paypal_remind", "/remind", (200, b"{}")), ("paypal_send", "/send", None),
                 ("paypal_send", "/send", (503, b"")), ("paypal_send", "/send", (200, b"<html>")))
        for action, endpoint, answer in cases:
            with self.subTest(action=action, answer=answer):
                self.setUp()
                invoice(self.con, "INV-1", "D1", 48000, sent=(action == "paypal_remind"))
                if action == "paypal_send":
                    self.fake.invoice["status"] = "DRAFT"
                d = plan(self.con, NOW)[0]
                self.assertEqual(d["action"], action)
                rail = self._lost(endpoint, answer)
                with self.assertRaises(paypal.Ambiguous):
                    execute(rail, self.con, dict(d), NOTE, NOW)
                self.assertNotIn("paypal_claim", self.meta())
                self.assertEqual(self._touches(), [(NOW.isoformat(), "pending")])
                for minutes in (1, 2, 60 * 24 * 7 - 1):
                    self.assertEqual(plan(self.con, NOW + timedelta(minutes=minutes))[0]["action"], "wait")
                with self.assertRaisesRegex(RailError, "cadence"):
                    execute(rail, self.con, dict(d), NOTE, NOW + timedelta(minutes=1))
                self.assertEqual(self._posts("/send", "/remind"), [endpoint[1:]])        # one email, not two
                self.assertEqual(resolve_attempts(self.con, NOW + timedelta(days=8)),
                                 {"paid": 0, "no_answer": 0, "not_placed": 1, "open": 0})
                self.assertEqual(p_pay(self.con, "D1", "email"), (None, 0))

    def test_a_lost_send_is_settled_by_a_get_after_the_cadence(self):
        # The send's answer was lost: after 7 days plan offers the send again (paypal_sent was never set); the GET
        # sees SENT, no second /send, and the first touch stays the only one (UNCLAIM_IF_HELD drops the new one).
        invoice(self.con, "INV-1", "D1", 48000)
        self.fake.invoice["status"] = "DRAFT"
        with self.assertRaises(paypal.Ambiguous):
            execute(self._lost("/send"), self.con, plan(self.con, NOW)[0], NOTE, NOW)
        later = NOW + timedelta(days=7)
        d = plan(self.con, later)[0]
        self.assertEqual(d["action"], "paypal_send")
        self.assertEqual(execute(self.rail, self.con, d, NOTE, later)["status"], "already_sent")
        self.assertEqual(self._touches(), [(NOW.isoformat(), "pending")])
        self.assertEqual(self._posts("/send", "/remind"), ["send"])
        self.assertEqual(plan(self.con, later + timedelta(minutes=1))[0]["action"], "paypal_remind")

    def test_already_sent_with_no_touch_holds_the_cadence(self):
        # PayPal has the stored draft as SENT and Settle has no touch for it (sent from PayPal's site, or a database
        # from before H1): PayPal emailed the debtor at a time Settle does not know, so this claim's pending touch stays
        # and holds the 7 days; before, a reminder went out a minute later.
        invoice(self.con, "INV-1", "D1", 48000)
        self.con.execute("UPDATE invoices SET metadata_json = ? WHERE id = 'INV-1'",
                         (json.dumps({"paypal_invoice_id": "INV2-AAAA-BBBB-CCCC-DDDD"}),))
        self.assertEqual(execute(self.rail, self.con, plan(self.con, NOW)[0], NOTE, NOW)["status"], "already_sent")
        self.assertEqual(self._touches(), [(NOW.isoformat(), "pending")])
        self.assertEqual(plan(self.con, NOW + timedelta(minutes=1))[0]["action"], "wait")
        self.assertEqual(self._posts("/send", "/remind"), [])

    def test_already_sent_with_only_an_unrelated_old_touch_holds_the_cadence(self):
        # Ayanami's review of b642b39: _claim lets a send through only when every touch is 7 days old or more, so
        # "another touch exists" is not "another touch holds the cadence". An old email from another path (the
        # Resend skill, the seed) plus a draft sent outside Settle at an unknown time: no reminder a minute later.
        invoice(self.con, "INV-1", "D1", 48000)
        self.con.execute("UPDATE invoices SET metadata_json = ? WHERE id = 'INV-1'",
                         (json.dumps({"paypal_invoice_id": "INV2-AAAA-BBBB-CCCC-DDDD"}),))
        self.con.execute("INSERT INTO attempts (ts, invoice_id, debtor_id, channel, outcome, cost_cents)"
                         " VALUES (?, 'INV-1', 'D1', 'email', NULL, 1)", ((NOW - timedelta(days=30)).isoformat(),))
        self.assertEqual(execute(self.rail, self.con, plan(self.con, NOW)[0], NOTE, NOW)["status"], "already_sent")
        claims = self.con.execute("SELECT json_extract(metadata_json, '$.claim') FROM attempts ORDER BY id").fetchall()
        self.assertEqual(claims, [(None,), ("pending",)])          # the old email, then this claim's pending touch
        self.assertEqual(plan(self.con, NOW + timedelta(minutes=1))[0]["action"], "wait")
        self.assertEqual(self._posts("/send", "/remind"), [])

    def test_no_answer_before_the_email_releases_the_touch(self):
        # Only the emailing POST holds the cadence. A GET without answer (still_awaited, or the reused draft's GET) is
        # a plain RailError; a draft whose creation got no answer never emailed anyone (an orphan draft at most):
        # in both, the touch goes and a retry at once goes through, with one email.
        for action, endpoint in (("paypal_remind", "/INV2-AAAA-BBBB-CCCC-DDDD"), ("paypal_send", "/invoices")):
            with self.subTest(action=action):
                self.setUp()
                invoice(self.con, "INV-1", "D1", 48000, sent=(action == "paypal_remind"))
                if action == "paypal_send":
                    self.fake.invoice["status"] = "DRAFT"
                d = plan(self.con, NOW)[0]
                with self.assertRaises(RailError) as cm:
                    execute(self._lost(endpoint), self.con, dict(d), NOTE, NOW)
                self.assertEqual(isinstance(cm.exception, paypal.Ambiguous), action == "paypal_send")
                self.assertEqual((self._touches(), "paypal_claim" in self.meta()), ([], False))
                self.assertEqual(execute(self.rail, self.con, dict(d), NOTE, NOW)["status"], "done")
                self.assertEqual(self._posts("/send", "/remind"), [action.split("_")[1]])
                self.assertEqual([t[1] for t in self._touches()], ["real"])

    def test_an_unexpected_error_before_the_reminder_releases_the_touch(self):
        # still_awaited's GET answers 200 with JSON that is not an invoice (a list): an error the rail does not know,
        # but it came before the /remind, so no email can have gone out: the touch goes, as for a refusal.
        invoice(self.con, "INV-1", "D1", 48000, sent=True)
        d = plan(self.con, NOW)[0]
        with self.assertRaises(AttributeError):
            execute(self._lost("/INV2-AAAA-BBBB-CCCC-DDDD", (200, b"[]")), self.con, dict(d), NOTE, NOW)
        self.assertEqual((self._touches(), self._posts("/send", "/remind")), ([], []))
        self.assertNotIn("paypal_claim", self.meta())

    def test_a_send_the_gate_stops_before_it_leaves_releases_the_touch(self):
        # A reused draft goes straight to rail.send, whose QA gate runs before the POST: a Blocked there is a definite
        # refusal (no request left), so the touch goes and the cadence is not held for an email that never existed.
        invoice(self.con, "INV-1", "D1", 48000)
        self.con.execute("UPDATE invoices SET metadata_json = ? WHERE id = 'INV-1'",
                         (json.dumps({"paypal_invoice_id": "INV2-AAAA-BBBB-CCCC-DDDD"}),))
        self.fake.invoice["status"] = "DRAFT"
        d = plan(self.con, NOW)[0]
        with self.assertRaises(Blocked):
            execute(self.rail, self.con, dict(d), "", NOW)
        self.assertEqual((self._touches(), self._posts("/send", "/remind")), ([], []))
        self.assertEqual(execute(self.rail, self.con, dict(d), NOTE, NOW)["status"], "done")

    def test_the_claim_takes_the_write_lock_before_it_reads(self):
        # Asuka's review of R1-R4, note 1 (D15): with a deferred BEGIN two runs both read and the loser fails with
        # sqlite3.OperationalError ("database is locked", measured with 2 OS processes) instead of the RailError that
        # paypal-plan.py reports and moves past. BEGIN IMMEDIATE takes the write lock before the first read.
        invoice(self.con, "INV-1", "D1", 48000, sent=True)
        seen = []
        self.con.set_trace_callback(seen.append)
        try:
            decide._claim(self.con, "INV-1", "paypal_remind", NOW)
        finally:
            self.con.set_trace_callback(None)
        self.assertEqual(seen[0], "BEGIN IMMEDIATE")

    def _last_write_fails(self):
        # Hole 3a (R1, measured by R2): the POST went out, then the write that records the touch fails ("database is
        # locked", or the run dies). Only the writes that touch attempts fail here; the claim and the draft id don't.
        real = decide._write

        def write(con, *stmts):
            if any(" attempts " in sql and not sql.startswith("DELETE") for sql, _ in stmts):
                raise sqlite3.OperationalError("database is locked")
            return real(con, *stmts)
        return mock.patch.object(decide, "_write", write)

    def _age_the_claim(self):
        old = (datetime.now(timezone.utc) - decide.SEND_CLAIM_TTL - timedelta(minutes=1)).isoformat()
        self.con.execute("UPDATE invoices SET metadata_json = json_set(metadata_json, '$.paypal_claim', ?)"
                         " WHERE id = 'INV-1'", (old,))

    def test_a_reminder_whose_last_write_failed_is_not_sent_again(self):
        invoice(self.con, "INV-1", "D1", 48000, sent=True)
        d = plan(self.con, NOW)[0]
        with self._last_write_fails(), self.assertRaises(sqlite3.OperationalError):
            execute(self.rail, self.con, dict(d), NOTE, NOW)
        self._age_the_claim()                                       # past SEND_CLAIM_TTL: the claim no longer stops
        with self.assertRaisesRegex(RailError, "cadence"):
            execute(self.rail, self.con, dict(d), NOTE, NOW + timedelta(hours=1))
        self.assertEqual(plan(self.con, NOW + timedelta(hours=1))[0]["action"], "wait")
        self.assertEqual(len([p for p in self.fake.paths() if p[1].endswith("/remind")]), 1)
        # Whether that email went out is unknown to Settle: never credited, and P_pay(email) does not learn from it.
        self.assertEqual(resolve_attempts(self.con, NOW + timedelta(days=8)),
                         {"paid": 0, "no_answer": 0, "not_placed": 1, "open": 0})
        self.assertEqual(p_pay(self.con, "D1", "email"), (None, 0))

    def test_a_send_whose_last_write_failed_is_not_sent_again(self):
        invoice(self.con, "INV-1", "D1", 48000)
        d = plan(self.con, NOW)[0]
        with self._last_write_fails(), self.assertRaises(sqlite3.OperationalError):
            execute(self.rail, self.con, dict(d), NOTE, NOW)
        self._age_the_claim()
        with self.assertRaisesRegex(RailError, "cadence"):
            execute(self.rail, self.con, dict(d), NOTE, NOW + timedelta(hours=1))
        self.assertEqual(len([p for p in self.fake.paths() if p[1].endswith("/send")]), 1)

    def test_a_pending_touch_left_by_a_dead_run_holds_the_cadence_and_is_never_credited(self):
        # A run died after claiming: the POST may or may not have gone out, so the pending row is not dropped when
        # SEND_CLAIM_TTL passes (that would send twice when it did go out); it holds the cadence and ends not_placed.
        invoice(self.con, "INV-1", "D1", 48000, sent=True)
        d = plan(self.con, NOW)[0]
        self.con.execute("INSERT INTO attempts (ts, invoice_id, debtor_id, channel, cost_cents, metadata_json) VALUES"
                         " (?, 'INV-1', 'D1', 'email', 0, '{\"rail\": \"paypal\", \"action\": \"paypal_remind\","
                         " \"claim\": \"pending\"}')", ((NOW - timedelta(hours=1)).isoformat(),))
        with self.assertRaisesRegex(RailError, "cadence"):
            execute(self.rail, self.con, dict(d), NOTE, NOW)
        self.assertEqual(self.fake.calls, [])
        self.con.execute("INSERT INTO ledger (ts, kind, concept, amount_cents) VALUES (?, 'earn', 'recovery_INV-1', 48000)",
                         ((NOW + timedelta(days=1)).isoformat(),))
        self.assertEqual(resolve_attempts(self.con, NOW + timedelta(days=3))["open"], 1)
        self.assertEqual(resolve_attempts(self.con, NOW + timedelta(days=7)),
                         {"paid": 0, "no_answer": 0, "not_placed": 1, "open": 0})
        self.assertEqual(p_pay(self.con, "D1", "email"), (None, 0))

    def test_the_send_keeps_metadata_written_while_it_waits_on_paypal(self):
        # Hole 3b (R1): the send stored the metadata it read when claiming, whole, over anything written meanwhile.
        invoice(self.con, "INV-1", "D1", 48000)
        real = self.fake.__call__

        def other_writer_during_send(method, url, headers, body):
            if url.endswith("/send"):
                self.con.execute("UPDATE invoices SET metadata_json = json_set(metadata_json, '$.other', 'kept')"
                                 " WHERE id = 'INV-1'")
            return real(method, url, headers, body)
        execute(PayPalRail("cid", "secret", transport=other_writer_during_send), self.con, plan(self.con, NOW)[0],
                NOTE, NOW)
        self.assertEqual(self.meta(), {"paypal_invoice_id": "INV2-AAAA-BBBB-CCCC-DDDD", "paypal_sent": True,
                                       "other": "kept"})

    def test_a_touch_whose_last_write_succeeds_is_no_longer_pending(self):
        invoice(self.con, "INV-1", "D1", 48000, sent=True)
        execute(self.rail, self.con, plan(self.con, NOW)[0], NOTE, NOW)
        self.assertEqual(self.con.execute("SELECT metadata_json FROM attempts").fetchall(),
                         [(json.dumps({"rail": "paypal", "action": "paypal_remind"}),)])

    def test_remind_calls_remind_once(self):
        invoice(self.con, "INV-1", "D1", 48000, sent=True)
        d = plan(self.con, NOW)[0]
        execute(self.rail, self.con, d, NOTE, NOW)
        with self.assertRaises(RailError):                                          # same decision run twice
            execute(self.rail, self.con, d, NOTE, NOW + timedelta(hours=1))
        self.assertEqual([p for p in self.fake.paths() if p[1] != "/v1/oauth2/token"],
                         [("GET", "/v2/invoicing/invoices/INV2-AAAA-BBBB-CCCC-DDDD"),     # still awaited? then remind
                          ("POST", "/v2/invoicing/invoices/INV2-AAAA-BBBB-CCCC-DDDD/remind")])

    def test_blocked_wait_and_skip_never_call_paypal(self):
        for action in ("blocked", "wait", "skip"):
            self.assertEqual(execute(self.rail, self.con, {"action": action, "invoice_id": "INV-1"}, NOTE, NOW),
                             {"status": "no_call", "action": action})
        self.assertEqual(self.fake.calls, [])

    def test_the_qa_gate_runs_again_on_fresh_data(self):
        invoice(self.con, "INV-1", "D1", 48000, sent=True)
        d = plan(self.con, NOW)[0]
        self.assertEqual(d["action"], "paypal_remind")
        self.con.execute("UPDATE debtors SET opt_out = 1 WHERE id = 'D1'")           # opts out after the plan
        with self.assertRaises(Blocked):
            execute(self.rail, self.con, d, NOTE, NOW)
        self.assertEqual(self.fake.calls, [])

    def test_record_appends_zero_amount_decisions(self):
        invoice(self.con, "INV-1", "D1", 48000)
        ds = plan(self.con, NOW)
        self.assertEqual(record(self.con, ds, NOW), 1)
        self.assertEqual(self.con.execute("SELECT kind, concept, amount_cents FROM ledger").fetchall(),
                         [("decision", "prioritize_INV-1", 0)])


class HandoffTests(unittest.TestCase):
    """sms and voz are carried out by Twilio skills; Settle records the touch before the handoff (Ayanami, 09:19)."""

    def setUp(self):
        self.con = db()
        self.fake = awaiting(FakePayPal())
        self.rail = PayPalRail("cid", "secret", transport=self.fake)
        debtor(self.con, "D1")
        invoice(self.con, "INV-1", "D1", 48000, sent=True)
        history(self.con, "D1", "voz", 20, 5)
        history(self.con, "D1", "email", 20, 1)

    def test_a_call_is_recorded_so_the_next_day_waits(self):
        d = plan(self.con, NOW, budget_cents=120)[0]
        self.assertEqual(d["action"], "voz")
        out = execute(self.rail, self.con, d, "", NOW)
        self.assertEqual((out["status"], out["skill"]), ("handoff", "settle-place-call"))
        self.assertIsInstance(out["attempt_id"], int)
        row = self.con.execute("SELECT channel, outcome, cost_cents, json_extract(metadata_json, '$.rail')"
                               " FROM attempts WHERE invoice_id = 'INV-1'").fetchall()
        self.assertEqual(row, [("voz", None, 120, "handoff")])
        self.assertEqual(plan(self.con, NOW + timedelta(days=1), budget_cents=120)[0]["action"], "wait")
        with self.assertRaises(RailError):                                          # same decision run twice
            execute(self.rail, self.con, d, "", NOW + timedelta(hours=1))

    def test_a_payment_after_the_call_is_credited_to_the_call(self):
        self.con.execute("INSERT INTO attempts (ts, invoice_id, debtor_id, channel, metadata_json) VALUES"
                         " (?, 'INV-1', 'D1', 'email', '{\"rail\": \"paypal\", \"action\": \"paypal_remind\"}')",
                         ((NOW - timedelta(days=9)).isoformat(),))
        t_call = NOW - timedelta(days=2)
        d = plan(self.con, t_call, budget_cents=120)[0]
        out = execute(self.rail, self.con, d, "", t_call)
        self.assertEqual(confirm_handoff(self.con, out["attempt_id"], True, t_call + timedelta(minutes=5)),
                         {"attempt_id": out["attempt_id"], "handoff": "done"})              # the skill placed the call
        self.con.execute("INSERT INTO ledger (ts, kind, concept, amount_cents) VALUES (?, 'earn', 'recovery_INV-1', 48000)",
                         ((t_call + timedelta(hours=3)).isoformat(),))
        self.assertEqual(resolve_attempts(self.con, NOW), {"paid": 1, "no_answer": 1, "not_placed": 0, "open": 0})
        got = dict(self.con.execute("SELECT channel, outcome FROM attempts WHERE invoice_id = 'INV-1'").fetchall())
        self.assertEqual(got, {"email": "no_answer", "voz": "paid"})
        p, n = p_pay(self.con, "D1", "voz")
        self.assertEqual((round(float(p), 4), n), (round(6 / 21, 4), 21))

    def test_fresh_opt_out_or_missing_phone_stop_the_handoff(self):
        d = plan(self.con, NOW, budget_cents=120)[0]
        self.con.execute("UPDATE debtors SET opt_out = 1 WHERE id = 'D1'")
        with self.assertRaises(Blocked):
            execute(self.rail, self.con, d, "", NOW)
        self.con.execute("UPDATE debtors SET opt_out = 0, contact_phone = NULL WHERE id = 'D1'")
        with self.assertRaises(RailError):
            execute(self.rail, self.con, d, "", NOW)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM attempts WHERE invoice_id = 'INV-1'").fetchone()[0], 0)

    def test_two_overlapping_runs_hand_off_one_call(self):
        # Ayanami's review of 9f42d80 (1): a second --execute with the same plan touches the invoice while this run
        # waits on PayPal's GET; the cadence must be checked again under the write lock.
        d = plan(self.con, NOW, budget_cents=120)[0]
        real = self.fake.__call__

        def rival_runs_during_get(method, url, headers, body):
            if method == "GET" and not getattr(rival_runs_during_get, "done", False):
                rival_runs_during_get.done = True
                rival = PayPalRail("cid", "secret", transport=awaiting(FakePayPal()))
                self.assertEqual(execute(rival, self.con, dict(d), "", NOW)["status"], "handoff")
            return real(method, url, headers, body)
        with self.assertRaises(RailError):
            execute(PayPalRail("cid", "secret", transport=rival_runs_during_get), self.con, d, "", NOW)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM attempts WHERE invoice_id = 'INV-1'").fetchone()[0], 1)

    def test_a_paypal_touch_in_flight_stops_the_handoff(self):
        # Ayanami's cross race (review of R2): a reminder (or a send) has claimed the invoice and waits on PayPal; its
        # touch is not in attempts yet, so only its claim tells a call or an sms that the invoice is being touched.
        d = plan(self.con, NOW, budget_cents=120)[0]
        self.assertEqual(d["action"], "voz")
        base = {"paypal_invoice_id": "INV2-AAAA-BBBB-CCCC-DDDD", "paypal_sent": True}
        for age, stops in ((timedelta(minutes=1), True), (decide.SEND_CLAIM_TTL + timedelta(minutes=1), False)):
            at = (datetime.now(timezone.utc) - age).isoformat()
            self.con.execute("UPDATE invoices SET metadata_json = ? WHERE id = 'INV-1'",
                             (json.dumps({**base, "paypal_claim": at}),))
            if stops:
                for action in ("voz", "sms"):
                    with self.assertRaisesRegex(RailError, "another run claimed this invoice at " + re.escape(at)):
                        execute(self.rail, self.con, dict(d, action=action), "", NOW)
                self.assertEqual(
                    self.con.execute("SELECT COUNT(*) FROM attempts WHERE invoice_id = 'INV-1'").fetchone()[0], 0)
            else:                                        # a claim older than SEND_CLAIM_TTL was left by a dead run
                self.assertEqual(execute(self.rail, self.con, dict(d), "", NOW)["status"], "handoff")


STATES = ["DRAFT", "SENT", "SCHEDULED", "PAID", "MARKED_AS_PAID", "CANCELLED", "REFUNDED", "PARTIALLY_PAID",
          "PARTIALLY_REFUNDED", "MARKED_AS_REFUNDED", "UNPAID", "PAYMENT_PENDING", "AUTO_CANCELLED", "PAID_EXTERNAL",
          "REFUNDED_EXTERNAL", "SHARED"]


class StillAwaitedTests(unittest.TestCase):
    """Ayanami's review of 6a3acd0: no reminder, sms or call on an invoice PayPal no longer awaits (A and C), and a
    handoff is credited only once its skill confirms it was placed (B)."""

    def setUp(self):
        self.con = db()
        self.fake = awaiting(FakePayPal())
        self.rail = PayPalRail("cid", "secret", transport=self.fake)
        debtor(self.con, "D1")
        invoice(self.con, "INV-1", "D1", 48000, sent=True)
        history(self.con, "D1", "voz", 20, 5)
        history(self.con, "D1", "email", 20, 1)
        self.con.execute("INSERT INTO attempts (ts, invoice_id, debtor_id, channel, metadata_json) VALUES"
                         " (?, 'INV-1', 'D1', 'email', '{\"rail\": \"paypal\", \"action\": \"paypal_send\"}')",
                         ((NOW - timedelta(days=8)).isoformat(),))

    def calls(self):
        return [p for p in self.fake.paths() if p[1] != "/v1/oauth2/token"]

    def handoffs(self):
        return self.con.execute("SELECT COUNT(*) FROM attempts WHERE json_extract(metadata_json, '$.rail') = 'handoff'"
                                ).fetchone()[0]

    def test_the_spec_has_16_states_and_only_three_await_the_payer(self):
        spec = json.loads((ROOT / "vendor" / "paypal" / "invoicing_v2.json").read_text())
        self.assertEqual(spec["components"]["schemas"]["invoice_status"]["enum"], STATES)   # a new state fails here
        self.assertEqual(AWAITING, {"SENT", "UNPAID", "PARTIALLY_PAID"})
        for st in STATES:
            self.fake.invoice["status"] = st
            if st in AWAITING:
                self.assertEqual(still_awaited(self.rail, "INV2-AAAA-BBBB-CCCC-DDDD", "INV-1")["status"], st)
            else:
                with self.assertRaises(NotAwaiting):
                    still_awaited(self.rail, "INV2-AAAA-BBBB-CCCC-DDDD", "INV-1")

    def test_a_already_paid_on_paypal_no_call_and_no_credit(self):
        self.fake.invoice.update(status="PAID", payments={"paid_amount": {"currency_code": "USD", "value": "480.00"}})
        d = plan(self.con, NOW, budget_cents=240)[0]
        self.assertEqual(d["action"], "voz")                                   # Settle does not know yet
        with self.assertRaises(NotAwaiting):
            execute(self.rail, self.con, d, "", NOW)
        self.assertEqual((self.calls(), self.handoffs()), ([("GET", "/v2/invoicing/invoices/INV2-AAAA-BBBB-CCCC-DDDD")], 0))
        self.assertEqual([r["status"] for r in sync_paid(self.rail, self.con)], ["booked"])
        resolve_attempts(self.con, NOW + timedelta(days=1))
        self.assertEqual(p_pay(self.con, "D1", "voz"), (Decimal("0.25"), 20))   # the call took no credit

    def test_a_remind_on_a_paid_invoice_is_not_sent(self):
        self.con.execute("DELETE FROM attempts WHERE invoice_id = 'INV-1'")
        self.fake.invoice["status"] = "MARKED_AS_PAID"
        d = plan(self.con, NOW)[0]
        self.assertEqual(d["action"], "paypal_remind")
        with self.assertRaises(NotAwaiting):
            execute(self.rail, self.con, d, NOTE, NOW)
        self.assertNotIn("/remind", "".join(p for _, p in self.calls()))

    def test_c_cancelled_on_paypal_stops_the_plan_after_a_sync(self):
        self.fake.invoice["status"] = "CANCELLED"
        stale = plan(self.con, NOW, budget_cents=240)[0]
        self.assertEqual([r["status"] for r in sync_paid(self.rail, self.con)], ["not_booked"])
        d = plan(self.con, NOW, budget_cents=240)[0]
        self.assertEqual((d["action"], d["reason"].split(":")[0]), ("skip", "paypal_status_CANCELLED"))
        with self.assertRaises(NotAwaiting):                                  # a stale plan is stopped by the GET
            execute(self.rail, self.con, stale, "", NOW)
        self.assertEqual(self.handoffs(), 0)

    def test_an_invoice_that_does_not_point_back_is_never_touched(self):
        self.fake.invoice["detail"]["reference"] = "INV-OTHER"
        d = plan(self.con, NOW, budget_cents=240)[0]
        with self.assertRaises(RailError):
            execute(self.rail, self.con, d, "", NOW)
        self.assertEqual(self.handoffs(), 0)

    def test_b_a_handoff_never_confirmed_is_never_credited(self):
        t_call = NOW - timedelta(days=8)
        self.con.execute("UPDATE attempts SET ts = ? WHERE invoice_id = 'INV-1'", ((t_call - timedelta(days=8)).isoformat(),))
        out = execute(self.rail, self.con, plan(self.con, t_call, budget_cents=240)[0], "", t_call)
        self.assertEqual(out["status"], "handoff")                              # nobody runs the skill
        self.con.execute("INSERT INTO ledger (ts, kind, concept, amount_cents) VALUES (?, 'earn', 'recovery_INV-1', 48000)",
                         ((t_call + timedelta(days=3)).isoformat(),))          # paid from PayPal's original email
        self.assertEqual(resolve_attempts(self.con, t_call + timedelta(days=2)),
                         {"paid": 0, "no_answer": 1, "not_placed": 0, "open": 1})
        self.assertEqual(resolve_attempts(self.con, NOW), {"paid": 0, "no_answer": 0, "not_placed": 1, "open": 0})
        self.assertEqual(p_pay(self.con, "D1", "voz"), (Decimal("0.25"), 20))   # not counted at all

    def pending_call_inside_the_reminder_window(self):
        # With a 14-day window a call 7 days after a reminder falls inside the reminder's window: until the skill
        # confirms the call, a payment on day 9 cannot be given to either touch.
        self.con.execute("UPDATE attempts SET ts = ? WHERE invoice_id = 'INV-1'", ((NOW - timedelta(days=10)).isoformat(),))
        out = execute(self.rail, self.con, {"action": "voz", "invoice_id": "INV-1"}, "", NOW - timedelta(days=3))
        self.con.execute("INSERT INTO ledger (ts, kind, concept, amount_cents) VALUES (?, 'earn', 'recovery_INV-1', 48000)",
                         ((NOW - timedelta(days=1)).isoformat(),))
        self.assertEqual(resolve_attempts(self.con, NOW, 14), {"paid": 0, "no_answer": 0, "not_placed": 0, "open": 2})
        return out["attempt_id"]

    def outcomes(self):
        return dict(self.con.execute("SELECT channel, outcome FROM attempts WHERE invoice_id = 'INV-1'"))

    def test_b_a_pending_handoff_holds_the_window_then_a_placed_call_gets_the_payment(self):
        confirm_handoff(self.con, self.pending_call_inside_the_reminder_window(), True, NOW)
        self.assertEqual(resolve_attempts(self.con, NOW, 14), {"paid": 1, "no_answer": 1, "not_placed": 0, "open": 0})
        self.assertEqual(self.outcomes(), {"email": "no_answer", "voz": "paid"})

    def test_b_a_pending_handoff_holds_the_window_then_the_reminder_gets_it_if_not_placed(self):
        confirm_handoff(self.con, self.pending_call_inside_the_reminder_window(), False, NOW)
        self.assertEqual(resolve_attempts(self.con, NOW, 14), {"paid": 1, "no_answer": 0, "not_placed": 0, "open": 0})
        self.assertEqual(self.outcomes(), {"email": "paid", "voz": "not_placed"})

    def test_confirm_handoff_is_once_and_only_for_handoffs(self):
        out = execute(self.rail, self.con, plan(self.con, NOW, budget_cents=240)[0], "", NOW)
        confirm_handoff(self.con, out["attempt_id"], False, NOW)
        self.assertEqual(self.con.execute("SELECT outcome FROM attempts WHERE id = ?", (out["attempt_id"],)).fetchone()[0],
                         "not_placed")
        with self.assertRaises(RailError):
            confirm_handoff(self.con, out["attempt_id"], True, NOW)
        email = self.con.execute("SELECT id FROM attempts WHERE channel = 'email' AND invoice_id = 'INV-1'").fetchone()[0]
        with self.assertRaises(RailError):
            confirm_handoff(self.con, email, True, NOW)
        self.assertEqual(plan(self.con, NOW + timedelta(days=1), budget_cents=240)[0]["action"], "wait")  # cadence holds
        self.assertEqual(p_pay(self.con, "D1", "voz"), (Decimal("0.25"), 20))


class LearningTests(unittest.TestCase):
    def setUp(self):
        self.con = db()
        for n in (1, 2, 3):
            debtor(self.con, f"D{n}")
            invoice(self.con, f"INV-{n}", f"D{n}", 48000, sent=True)

    def touch(self, iid, did, ts):
        self.con.execute("INSERT INTO attempts (ts, invoice_id, debtor_id, channel, metadata_json)"
                         " VALUES (?, ?, ?, 'email', '{\"rail\": \"paypal\", \"action\": \"paypal_remind\"}')",
                         (ts.isoformat(), iid, did))

    def test_outcomes_follow_last_touch_attribution(self):
        self.touch("INV-1", "D1", NOW - timedelta(days=9))
        self.con.execute("INSERT INTO ledger (ts, kind, concept, amount_cents) VALUES (?, 'earn', 'recovery_INV-1', 48000)",
                         ((NOW - timedelta(days=7)).isoformat(),))
        self.touch("INV-2", "D2", NOW - timedelta(days=8))
        self.touch("INV-3", "D3", NOW - timedelta(days=2))
        self.assertEqual(resolve_attempts(self.con, NOW), {"paid": 1, "no_answer": 1, "not_placed": 0, "open": 1})
        got = dict(self.con.execute("SELECT invoice_id, outcome FROM attempts").fetchall())
        self.assertEqual(got, {"INV-1": "paid", "INV-2": "no_answer", "INV-3": None})

    def test_a_payment_after_the_window_is_not_attributed(self):
        self.touch("INV-1", "D1", NOW - timedelta(days=20))
        self.con.execute("INSERT INTO ledger (ts, kind, concept, amount_cents) VALUES (?, 'earn', 'recovery_INV-1', 48000)",
                         ((NOW - timedelta(days=10)).isoformat(),))
        self.assertEqual(resolve_attempts(self.con, NOW), {"paid": 0, "no_answer": 1, "not_placed": 0, "open": 0})

    def test_a_newer_touch_closes_the_older_one(self):
        self.touch("INV-1", "D1", NOW - timedelta(days=3))
        self.touch("INV-1", "D1", NOW - timedelta(days=1))
        self.assertEqual(resolve_attempts(self.con, NOW), {"paid": 0, "no_answer": 1, "not_placed": 0, "open": 1})

    def test_p_pay_learns_from_resolved_paypal_touches(self):
        for k in range(5):
            self.touch("INV-1", "D1", NOW - timedelta(days=60 - 8 * k))
        self.con.execute("INSERT INTO ledger (ts, kind, concept, amount_cents) VALUES (?, 'earn', 'recovery_INV-1', 1000)",
                         ((NOW - timedelta(days=59)).isoformat(),))
        self.assertEqual(p_pay(self.con, "D1", "email"), (None, 0))
        resolve_attempts(self.con, NOW)
        p, n = p_pay(self.con, "D1", "email")
        self.assertEqual((float(p), n), (0.2, 5))


if __name__ == "__main__":
    unittest.main()
