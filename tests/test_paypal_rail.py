"""Tests for rails/paypal.py. No network: a fake transport plays the PayPal sandbox.
Run from the repo root:  python3 -m unittest discover -s tests -v
"""
import base64
import http.client
import json
import socket
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rails import paypal  # noqa: E402
from rails.paypal import Blocked, PayPalRail, RailError, book_payment, build_invoice, handle_webhook, money, qa, to_cents  # noqa: E402
from rails.schema_check import validate  # noqa: E402

NOTE = ("Hola, soy un asistente de IA de Acme Distribución. Su factura INV-0101 de $480.00 sigue abierta. "
        "Puede pagarla en este enlace de PayPal. Si prefiere no recibir más mensajes, responde STOP.")
DEBTOR = {"id": "DBT-1", "name": "Padilla SA", "contact_email": "pagos@padilla.example", "consent": 1,
          "opt_out": 0, "language": "es-MX"}
INVOICE = {"id": "INV-0101", "amount_cents": 48000}
SIG = {"PAYPAL-AUTH-ALGO": "SHA256withRSA", "PAYPAL-CERT-URL": "https://api.sandbox.paypal.com/v1/notifications/certs/CERT-1",
       "PAYPAL-TRANSMISSION-ID": "t-1", "PAYPAL-TRANSMISSION-SIG": "c2ln", "PAYPAL-TRANSMISSION-TIME": "2026-10-14T13:00:00Z"}


class FakePayPal:
    """Records every call; answers like the sandbox would (shapes from vendor/paypal/*.json)."""

    def __init__(self):
        self.calls = []
        self.invoice = {"id": "INV2-AAAA-BBBB-CCCC-DDDD", "status": "DRAFT", "detail": {"reference": "INV-0101", "currency_code": "USD"}}
        self.verification = "SUCCESS"
        self.oauth_status = 200

    def __call__(self, method, url, headers, body):
        path = url.replace(paypal.SANDBOX, "")
        self.calls.append((method, path, headers, body))
        if path == "/v1/oauth2/token":
            return self.oauth_status, json.dumps({"access_token": "A21-token", "expires_in": 32400}).encode()
        if path == "/v2/invoicing/invoices" and method == "POST":
            return 201, json.dumps(self.invoice).encode()
        if path.endswith("/send"):
            self.invoice["status"] = "SENT"
            return 200, json.dumps({"href": "https://www.sandbox.paypal.com/invoice/p/#X"}).encode()
        if path.endswith("/remind"):
            return 204, b""
        if path == "/v1/notifications/verify-webhook-signature":
            return 200, json.dumps({"verification_status": self.verification}).encode()
        if method == "GET" and path.startswith("/v2/invoicing/invoices/"):
            return 200, json.dumps(self.invoice).encode()
        return 404, b"{}"

    def paths(self):
        return [(m, p) for m, p, _, _ in self.calls]


def make_db():
    con = sqlite3.connect(":memory:", isolation_level=None)
    con.executescript((ROOT / "app" / "schema.sql").read_text())
    con.execute("INSERT INTO pymes (id, name) VALUES ('PYME-ACME', 'Acme')")
    con.execute("INSERT INTO debtors (id, pyme_id, name, contact_email, consent, opt_out) VALUES ('DBT-1','PYME-ACME','Padilla SA','pagos@padilla.example',1,0)")
    con.execute("INSERT INTO invoices (id, pyme_id, debtor_id, amount_cents, due_date) VALUES ('INV-0101','PYME-ACME','DBT-1',48000,'2026-09-01')")
    return con


def earned(con):
    return con.execute("SELECT COALESCE(SUM(amount_cents),0), COUNT(*) FROM ledger WHERE kind='earn'").fetchone()


class SchemaTests(unittest.TestCase):
    def test_built_invoice_is_valid_against_paypal_spec(self):
        self.assertEqual(validate(build_invoice(INVOICE, DEBTOR, NOTE), "invoice"), [])

    def test_notification_body_is_valid(self):
        self.assertEqual(validate({"send_to_recipient": True, "note": NOTE}, "notification"), [])

    def test_validator_catches_what_the_spec_forbids(self):
        bad = build_invoice(INVOICE, DEBTOR, NOTE)
        bad["detail"]["payment_term"]["term_type"] = "NET_7"            # not in payment_term_type enum
        bad["items"][0]["unit_amount"]["value"] = "4,80.00"             # money.value pattern
        bad["items"][0]["quantity"] = 1                                 # must be a string
        bad["detail"]["currency_code"] = "USDX"                         # maxLength 3
        bad["detail"]["refrence"] = "typo"                              # unknown property
        bad["status"] = "PAID"                                          # readOnly in a request
        del bad["items"][0]["name"]                                     # item.required
        errs = "\n".join(validate(bad, "invoice"))
        for frag in ["term_type: not in enum", "value: does not match", "quantity: expected string",
                     "currency_code: longer than 3", "refrence: unknown property", "status: readOnly",
                     "items[0].name: required"]:
            self.assertIn(frag, errs)

    def test_note_over_4000_chars_is_rejected(self):
        self.assertTrue(any("longer than 4000" in e for e in validate({"note": "x" * 4001}, "notification")))

    def test_verify_body_accepts_echoed_event_only_under_webhook_event(self):
        body = {"auth_algo": "SHA256withRSA", "cert_url": "https://x", "transmission_id": "t-1", "transmission_sig": "c2ln",
                "transmission_time": "2026-10-14T13:00:00Z", "webhook_id": "W", "webhook_event": {"anything": 1}}
        self.assertEqual(validate(body, "verify_webhook_signature", "notifications_webhooks_v1.json", request=False,
                                  open_paths=("$.webhook_event",)), [])
        body["extra"] = 1
        self.assertTrue(validate(body, "verify_webhook_signature", "notifications_webhooks_v1.json", request=False,
                                 open_paths=("$.webhook_event",)))


class MoneyTests(unittest.TestCase):
    def test_money_round_trip(self):
        for c in (0, 1, 99, 100, 4000, 48000, 123456789):
            self.assertEqual(to_cents(money(c)), c)
        self.assertEqual(money(4000), {"currency_code": "USD", "value": "40.00"})

    def test_to_cents_rejects_bad_values(self):
        for m in ({"currency_code": "MXN", "value": "1.00"}, {"currency_code": "USD", "value": "1.001"},
                  {"currency_code": "USD", "value": "-1.00"}, {"currency_code": "USD", "value": "abc"}, None):
            with self.assertRaises(RailError):
                to_cents(m)


class GuardrailTests(unittest.TestCase):
    def test_qa_blocks_before_any_network_call(self):
        cases = [({**DEBTOR, "opt_out": 1}, NOTE, "debtor_opted_out"),
                 ({**DEBTOR, "consent": 0}, NOTE, "debtor_consent_missing"),
                 ({**DEBTOR, "contact_email": None}, NOTE, "contact_email_missing"),
                 (DEBTOR, NOTE.replace("asistente de IA", "equipo"), "disclosure_missing"),
                 (DEBTOR, NOTE.replace("responde STOP", "gracias"), "opt_out_text_missing")]
        for debtor, note, reason in cases:
            fake = FakePayPal()
            rail = PayPalRail("id", "secret", transport=fake)
            for action in (lambda: rail.create_draft(INVOICE, debtor, note),
                           lambda: rail.send("INV2-AAAA-BBBB-CCCC-DDDD", debtor, note),
                           lambda: rail.remind("INV2-AAAA-BBBB-CCCC-DDDD", debtor, note)):
                with self.assertRaises(Blocked) as cm:
                    action()
                self.assertEqual(str(cm.exception), reason)
            self.assertEqual(fake.calls, [], reason)

    def test_qa_is_case_insensitive(self):
        qa(DEBTOR, NOTE.replace("responde STOP", "RESPONDE stop").replace("asistente de IA", "ASISTENTE DE IA"))

    def test_live_base_url_is_refused(self):
        with self.assertRaises(RailError):
            PayPalRail("id", "secret", base_url="https://api-m.paypal.com")

    def test_bad_paypal_id_never_reaches_the_url(self):
        fake = FakePayPal()
        rail = PayPalRail("id", "secret", transport=fake)
        with self.assertRaises(RailError):
            rail.get("../../v1/oauth2/token")
        self.assertEqual(fake.calls, [])


class FlowTests(unittest.TestCase):
    def test_create_send_remind_calls_the_documented_endpoints(self):
        fake = FakePayPal()
        rail = PayPalRail("client-id", "client-secret", transport=fake)
        pid = rail.create_draft(INVOICE, DEBTOR, NOTE)
        rail.send(pid, DEBTOR, NOTE)
        rail.remind(pid, DEBTOR, NOTE)
        self.assertEqual(fake.paths(), [("POST", "/v1/oauth2/token"), ("POST", "/v2/invoicing/invoices"),
                                        ("POST", f"/v2/invoicing/invoices/{pid}/send"),
                                        ("POST", f"/v2/invoicing/invoices/{pid}/remind")])
        _, _, h, body = fake.calls[0]
        self.assertEqual(h["Authorization"], "Basic " + base64.b64encode(b"client-id:client-secret").decode())
        self.assertEqual(body, b"grant_type=client_credentials")
        sent = json.loads(fake.calls[1][3])
        self.assertEqual(sent["detail"]["reference"], "INV-0101")
        self.assertEqual(sent["items"][0]["unit_amount"], {"currency_code": "USD", "value": "480.00"})
        self.assertTrue(all(c[2]["Authorization"] == "Bearer A21-token" for c in fake.calls[1:]))

    def test_only_a_post_without_a_definite_answer_is_ambiguous(self):
        # H1 (Asuka's review of R1-R4): which failures may hide a POST PayPal already processed. A 4xx is a refusal; a
        # GET changes nothing; a token that never came back means no invoicing request left. Everything else after a
        # POST was handed over (no answer, a 5xx, an unexpected status, a 2xx body that is not JSON) is Ambiguous.
        pid = "INV2-AAAA-BBBB-CCCC-DDDD"

        def rail_with(fail_on, answer):
            fake = FakePayPal()

            def transport(method, url, headers, body):
                if url.endswith(fail_on):
                    if answer is None:
                        raise socket.timeout("timed out")
                    return answer
                return fake(method, url, headers, body)
            return PayPalRail("id", "secret", transport=transport)
        cases = ((("/remind", None), "remind", True), (("/remind", (500, b"{}")), "remind", True),
                 (("/remind", (200, b"{}")), "remind", True), (("/send", (200, b"<html>")), "send", True),
                 (("/send", (503, b"")), "send", True), (("/remind", (422, b"{}")), "remind", False),
                 (("/send", (404, b"{}")), "send", False), ((pid, None), "get", False), ((pid, (500, b"{}")), "get", False),
                 ((pid, (200, b"<html>")), "get", False), (("/oauth2/token", None), "remind", False),
                 (("/oauth2/token", (200, b"{}")), "remind", False), (("/oauth2/token", (200, b"<html>")), "send", False))
        for (fail_on, answer), op, ambiguous in cases:
            with self.subTest(fail_on=fail_on, answer=answer, op=op):
                rail = rail_with(fail_on, answer)
                call = {"remind": lambda: rail.remind(pid, DEBTOR, NOTE), "send": lambda: rail.send(pid, DEBTOR, NOTE),
                        "get": lambda: rail.get(pid)}[op]
                with self.assertRaises(RailError) as cm:
                    call()
                self.assertEqual(isinstance(cm.exception, paypal.Ambiguous), ambiguous, str(cm.exception))
                self.assertNotIn("secret", str(cm.exception))

    def test_an_incomplete_read_is_a_lost_answer_too(self):
        # Ayanami's M9 on b642b39: http.client.IncompleteRead is an HTTPException, not an OSError. Without it in
        # _TRANSPORT_ERRORS it escaped raw from paypal-plan.py: on the /remind it is Ambiguous, on the token a RailError.
        pid = "INV2-AAAA-BBBB-CCCC-DDDD"
        for fail_on, ambiguous in (("/remind", True), ("/oauth2/token", False)):
            with self.subTest(fail_on=fail_on):
                fake = FakePayPal()

                def transport(method, url, headers, body, fail_on=fail_on, fake=fake):
                    if url.endswith(fail_on):
                        raise http.client.IncompleteRead(b"")
                    return fake(method, url, headers, body)
                rail = PayPalRail("id", "secret", transport=transport)
                with self.assertRaises(RailError) as cm:
                    rail.remind(pid, DEBTOR, NOTE)
                self.assertEqual(isinstance(cm.exception, paypal.Ambiguous), ambiguous, str(cm.exception))

    def test_token_is_cached_until_near_expiry(self):
        fake, now = FakePayPal(), [1000.0]
        rail = PayPalRail("id", "secret", transport=fake, clock=lambda: now[0])
        rail.get("INV2-AAAA-BBBB-CCCC-DDDD"); rail.get("INV2-AAAA-BBBB-CCCC-DDDD")
        now[0] += 32400 - 30
        rail.get("INV2-AAAA-BBBB-CCCC-DDDD")
        self.assertEqual([p for _, p in fake.paths()].count("/v1/oauth2/token"), 2)

    def test_errors_never_carry_credentials(self):
        fake = FakePayPal(); fake.oauth_status = 401
        rail = PayPalRail("client-id", "very-secret", transport=fake)
        with self.assertRaises(RailError) as cm:
            rail.get("INV2-AAAA-BBBB-CCCC-DDDD")
        self.assertNotIn("very-secret", str(cm.exception) + repr(rail))


class LedgerTests(unittest.TestCase):
    def paid_invoice(self, status="PAID", value="480.00"):
        return {"id": "INV2-AAAA-BBBB-CCCC-DDDD", "status": status, "detail": {"reference": "INV-0101"},
                "payments": {"paid_amount": {"currency_code": "USD", "value": value}}}

    def test_paid_books_once_and_closes_the_invoice(self):
        con = make_db()
        self.assertEqual(book_payment(con, self.paid_invoice(), "WH-1")["delta_cents"], 48000)
        self.assertEqual(book_payment(con, self.paid_invoice(), "WH-1")["status"], "duplicate")
        self.assertEqual(earned(con), (48000, 1))
        self.assertEqual(con.execute("SELECT status FROM invoices WHERE id='INV-0101'").fetchone()[0], "paid")

    def test_partial_then_full_books_only_the_delta(self):
        con = make_db()
        book_payment(con, self.paid_invoice("PARTIALLY_PAID", "200.00"))
        self.assertEqual(con.execute("SELECT status FROM invoices WHERE id='INV-0101'").fetchone()[0], "open")
        book_payment(con, self.paid_invoice("PAID", "480.00"))
        self.assertEqual(earned(con), (48000, 2))

    def test_out_of_order_partial_after_full_books_nothing(self):
        con = make_db()
        book_payment(con, self.paid_invoice("PAID", "480.00"))
        with self.assertRaises(RailError):
            book_payment(con, self.paid_invoice("PARTIALLY_PAID", "200.00"))
        self.assertEqual(earned(con), (48000, 1))

    def test_paid_external_books_and_closes_like_marked_as_paid(self):
        con = make_db()
        self.assertEqual(book_payment(con, self.paid_invoice("PAID_EXTERNAL"))["delta_cents"], 48000)
        self.assertEqual(con.execute("SELECT status FROM invoices WHERE id='INV-0101'").fetchone()[0], "paid")

    def test_pending_and_unknown_states_book_nothing(self):
        con = make_db()
        for st in ("PAYMENT_PENDING", "SENT", "UNPAID", "CANCELLED", None):
            self.assertEqual(book_payment(con, self.paid_invoice(st))["delta_cents"], 0)
        self.assertEqual(earned(con), (0, 0))

    def test_overpayment_unknown_reference_and_missing_amount_are_refused(self):
        con = make_db()
        with self.assertRaises(RailError):
            book_payment(con, self.paid_invoice(value="480.01"))
        inv = self.paid_invoice(); inv["detail"]["reference"] = "INV-9999"
        with self.assertRaises(RailError):
            book_payment(con, inv)
        inv = self.paid_invoice(); del inv["payments"]
        with self.assertRaises(RailError):
            book_payment(con, inv)
        self.assertEqual(earned(con), (0, 0))
        self.assertFalse(con.in_transaction)


class WebhookTests(unittest.TestCase):
    def event(self, etype="INVOICING.INVOICE.PAID"):
        return {"id": "WH-1", "event_type": etype, "resource_type": "invoices",
                "resource": {"invoice": {"id": "INV2-AAAA-BBBB-CCCC-DDDD"}}}

    def setUp(self):
        self.fake = FakePayPal()
        self.fake.invoice.update(status="PAID", payments={"paid_amount": {"currency_code": "USD", "value": "480.00"}})
        self.rail = PayPalRail("id", "secret", transport=self.fake)
        self.con = make_db()
        self.con.execute("UPDATE invoices SET metadata_json = ? WHERE id = 'INV-0101'",   # a webhook only for what we sent
                         (json.dumps({"paypal_invoice_id": "INV2-AAAA-BBBB-CCCC-DDDD", "paypal_sent": True}),))

    def test_an_invoice_that_is_not_ours_is_acknowledged_and_books_nothing(self):
        # Ayanami's review of 6a3acd0, notes 3 and 4: permanent, so 2xx (not_ours), and the same rule as sync_paid
        raw = json.dumps(self.event()).encode()
        self.fake.invoice["detail"]["reference"] = "OTRA-REF"                       # no such Settle invoice
        self.assertEqual(handle_webhook(self.rail, self.con, SIG, raw, "W")["status"], "not_ours")
        self.fake.invoice["detail"]["reference"] = "INV-0101"                       # Settle stores another PayPal id
        self.con.execute("UPDATE invoices SET metadata_json = ? WHERE id = 'INV-0101'",
                         (json.dumps({"paypal_invoice_id": "INV2-BBBB-NO", "paypal_sent": True}),))
        out = handle_webhook(self.rail, self.con, SIG, raw, "W")
        self.assertEqual((out["status"], out["invoice_id"]), ("not_ours", "INV-0101"))
        self.assertEqual(earned(self.con), (0, 0))
        self.assertEqual(self.con.execute("SELECT status FROM invoices WHERE id='INV-0101'").fetchone()[0], "open")

    def test_paypal_answering_another_invoice_is_not_ours(self):
        self.fake.invoice["id"] = "INV2-ZZZZ"
        out = handle_webhook(self.rail, self.con, SIG, json.dumps(self.event()).encode(), "W")
        self.assertEqual((out["status"], out["why"], earned(self.con)), ("not_ours", "PayPal answered another invoice", (0, 0)))

    def test_verified_event_books_from_a_fresh_get(self):
        raw = json.dumps(self.event(), separators=(",", ":")).encode()   # not json.dumps' default: a re-serialized echo fails
        self.assertEqual(handle_webhook(self.rail, self.con, SIG, raw, "WEBHOOKID1")["delta_cents"], 48000)
        verify = next(c for c in self.fake.calls if c[1] == "/v1/notifications/verify-webhook-signature")
        sent = json.loads(verify[3])
        self.assertEqual(sent["transmission_id"], "t-1")
        self.assertEqual(sent["webhook_id"], "WEBHOOKID1")
        self.assertTrue(verify[3].endswith(b', "webhook_event": ' + raw + b"}"))   # echoed byte for byte
        self.assertIn(("GET", "/v2/invoicing/invoices/INV2-AAAA-BBBB-CCCC-DDDD"), self.fake.paths())

    def test_event_amounts_are_never_trusted(self):
        ev = self.event(); ev["resource"]["invoice"]["payments"] = {"paid_amount": {"currency_code": "USD", "value": "9999.00"}}
        self.fake.invoice["payments"]["paid_amount"]["value"] = "100.00"
        handle_webhook(self.rail, self.con, SIG, json.dumps(ev).encode(), "W")
        self.assertEqual(earned(self.con), (10000, 1))

    def test_failed_or_missing_signature_books_nothing(self):
        self.fake.verification = "FAILURE"
        self.assertEqual(handle_webhook(self.rail, self.con, SIG, json.dumps(self.event()).encode(), "W")["status"], "rejected")
        self.assertEqual(handle_webhook(self.rail, self.con, {}, json.dumps(self.event()).encode(), "W")["status"], "rejected")
        self.assertEqual(earned(self.con), (0, 0))

    def test_malformed_signature_headers_are_rejected_without_calls(self):
        bad = {**SIG, "PAYPAL-TRANSMISSION-SIG": "12345"}   # spec pattern ^(?!\\d+$)\\w+\\S+
        self.assertEqual(handle_webhook(self.rail, self.con, bad, json.dumps(self.event()).encode(), "W")["status"], "rejected")
        self.assertEqual(self.fake.calls, [])

    def test_other_event_types_are_ignored_without_calls(self):
        self.assertEqual(handle_webhook(self.rail, self.con, SIG, json.dumps(self.event("INVOICING.INVOICE.UPDATED")).encode(), "W")["status"], "ignored")
        self.assertEqual(self.fake.calls, [])

    def test_resource_with_top_level_id_is_accepted(self):
        ev = self.event(); ev["resource"] = {"id": "INV2-AAAA-BBBB-CCCC-DDDD"}
        self.assertEqual(handle_webhook(self.rail, self.con, SIG, json.dumps(ev).encode(), "W")["delta_cents"], 48000)

    def test_replayed_webhook_books_once(self):
        raw = json.dumps(self.event()).encode()
        handle_webhook(self.rail, self.con, SIG, raw, "W")
        self.assertEqual(handle_webhook(self.rail, self.con, SIG, raw, "W")["status"], "duplicate")
        self.assertEqual(earned(self.con), (48000, 1))


if __name__ == "__main__":
    unittest.main()
