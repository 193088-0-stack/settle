"""rails/paypal.py — PayPal Invoicing v2 rail for Settle (sandbox only).

Replaces the Stripe pay link with a PayPal invoice: create draft -> send -> remind. Payment comes back as the
INVOICING.INVOICE.PAID webhook; PayPal verifies its signature, the rail re-reads the invoice by GET (the event
body is never trusted for amounts) and the ledger books only the paid amount PayPal reports, once.
Contract: docs/PAYPAL-RAIL.md. Every request body is checked against PayPal's own OpenAPI spec (vendor/paypal/)
before it leaves the process. Stdlib only. Credentials come from the caller and never appear in errors or repr.
"""
from __future__ import annotations

import base64
import http.client
import json
import re
import sqlite3
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from rails.schema_check import validate

SANDBOX = "https://api-m.sandbox.paypal.com"
DISCLOSURE = ("asistente de ia", "ai assistant")                       # skills/settle-qa.md, check 3
OPT_OUT = ("responde stop", "reply stop", "para no recibir más")         # skills/settle-qa.md, check 4
BOOKABLE = {"PAID", "MARKED_AS_PAID", "PAID_EXTERNAL", "PARTIALLY_PAID"}  # PAYMENT_PENDING is never booked
SETTLED = {"PAID", "MARKED_AS_PAID", "PAID_EXTERNAL"}
# A follow-up touch (remind, sms, voz) goes only while PayPal still awaits the payer. Of the 16 states of the spec's
# invoice_status enum, these are the ones whose description says the payer still owes: SENT "The payment is awaited
# from the payer", UNPAID "The invoicer is yet to receive the payment from the payer", PARTIALLY_PAID "The payer has
# partially paid". Everything else stops the touch (paid, pending review, cancelled, refunded, draft, scheduled,
# shared outside PayPal). tests/test_decide.py classifies all 16, so a new state in the spec fails the suite.
AWAITING = {"SENT", "UNPAID", "PARTIALLY_PAID"}
_PAYPAL_ID = re.compile(r"[A-Za-z0-9-]{1,64}")
_SIG_HEADERS = {"auth_algo": "paypal-auth-algo", "cert_url": "paypal-cert-url",
                "transmission_id": "paypal-transmission-id", "transmission_sig": "paypal-transmission-sig",
                "transmission_time": "paypal-transmission-time"}


class Blocked(Exception):
    """A guardrail stopped the action before any network call."""


class RailError(Exception):
    """PayPal answered something the rail will not act on."""


class NotAwaiting(RailError):
    """PayPal no longer awaits payment on this invoice: no touch (paypal-sync books what was paid)."""


class Ambiguous(RailError):
    """A POST whose outcome is unknown: it may have reached PayPal and been processed, but no definite answer came back
    (the transport failed once the request was handed over, a 5xx, a status the rail does not expect, or a 2xx body
    that is not JSON). The caller acts as if PayPal may have done it. A GET is never ambiguous: it changes nothing.
    Only a 4xx, or a check that stops the call before it leaves, is a definite refusal (Asuka's review of R1-R4, H1)."""


_TRANSPORT_ERRORS = (OSError, http.client.HTTPException)   # timeout, refused, reset, DNS, TLS, incomplete read


def points_back(inv: dict, paypal_id, ref) -> bool:
    """The one rule the sync, the webhook and execute share: PayPal's invoice and Settle's point at each other
    (same PayPal id, and detail.reference = the Settle invoice id)."""
    return bool(paypal_id) and inv.get("id") == paypal_id and (inv.get("detail") or {}).get("reference") == ref


def _stored_paypal_id(raw):
    try:
        meta = json.loads(raw or "{}")
    except ValueError:
        return None
    return meta.get("paypal_invoice_id") if isinstance(meta, dict) else None


def http_transport(method: str, url: str, headers: dict, body: bytes | None) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def money(cents: int, currency: str = "USD") -> dict:
    if cents < 0:
        raise RailError("negative amount")
    return {"currency_code": currency, "value": f"{cents // 100}.{cents % 100:02d}"}


def to_cents(m, currency: str = "USD") -> int:
    if not isinstance(m, dict) or m.get("currency_code") != currency:
        raise RailError(f"currency mismatch: expected {currency}")
    try:
        d = Decimal(str(m["value"]))
    except (InvalidOperation, KeyError):
        raise RailError("bad money value") from None
    if d < 0 or d != d.quantize(Decimal("0.01")):
        raise RailError("money value must be >= 0 with at most 2 decimals")
    return int(d * 100)


def qa(debtor: dict, text: str) -> None:
    """Gate before PayPal emails the debtor. Same checks as skills/settle-qa.md 1-4, case-insensitive."""
    if debtor.get("opt_out"):
        raise Blocked("debtor_opted_out")
    if not debtor.get("consent"):
        raise Blocked("debtor_consent_missing")
    if not debtor.get("contact_email"):
        raise Blocked("contact_email_missing")
    low = (text or "").lower()
    if not any(p in low for p in DISCLOSURE):
        raise Blocked("disclosure_missing")
    if not any(p in low for p in OPT_OUT):
        raise Blocked("opt_out_text_missing")


def build_invoice(invoice: dict, debtor: dict, note: str) -> dict:
    """Draft invoice body. The original due date already passed, so the PayPal invoice is due on receipt;
    Settle's invoice id travels in detail.reference and maps the payment back."""
    return {
        "detail": {"currency_code": "USD", "reference": invoice["id"], "note": note,
                   "payment_term": {"term_type": "DUE_ON_RECEIPT"}},
        "primary_recipients": [{"billing_info": {"business_name": debtor["name"],
                                                 "email_address": debtor["contact_email"],
                                                 "language": debtor.get("language") or "es-MX"}}],
        "items": [{"name": f"Factura {invoice['id']}", "quantity": "1",
                   "unit_amount": money(invoice["amount_cents"])}],
    }


class PayPalRail:
    def __init__(self, client_id: str, client_secret: str, transport=http_transport, base_url: str = SANDBOX,
                 clock=time.time):
        if base_url != SANDBOX:
            raise RailError("sandbox only: live PayPal is a decision for Enrique")
        self._id, self._secret = client_id, client_secret
        self._t, self._base, self._clock = transport, base_url, clock
        self._tok, self._exp = None, 0.0

    def __repr__(self) -> str:
        return "PayPalRail(sandbox)"

    def _token(self) -> str:
        if self._tok and self._clock() < self._exp - 60:
            return self._tok
        basic = base64.b64encode(f"{self._id}:{self._secret}".encode()).decode()
        try:   # a token is not an action on the debtor: a token that never came back is a plain, definite failure
            st, raw = self._t("POST", self._base + "/v1/oauth2/token",
                              {"Authorization": "Basic " + basic, "Content-Type": "application/x-www-form-urlencoded"},
                              b"grant_type=client_credentials")
        except _TRANSPORT_ERRORS as e:
            raise RailError(f"oauth failed: no answer ({type(e).__name__})") from None
        if st != 200:
            raise RailError(f"oauth failed: HTTP {st}")
        try:
            d = json.loads(raw)
            self._tok, self._exp = d["access_token"], self._clock() + float(d.get("expires_in", 0))
        except (ValueError, KeyError, TypeError, AttributeError):
            raise RailError("oauth failed: the answer has no usable token") from None
        return self._tok

    def _call(self, method, path, body=None, schema=None, spec="invoicing_v2.json", ok=(200,), request=True,
              open_paths=(), raw=None):
        if schema is not None:
            errs = validate(body, schema, spec, request=request, open_paths=open_paths)
            if errs:
                raise RailError(f"{schema} body violates PayPal's spec: {errs[:5]}")
        headers = {"Authorization": "Bearer " + self._token(), "Content-Type": "application/json",
                   "Prefer": "return=representation"}
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        lost = RailError if method == "GET" else Ambiguous     # from here on, a POST may already be done at PayPal
        try:
            st, out = self._t(method, self._base + path, headers, data)
        except _TRANSPORT_ERRORS as e:
            raise lost(f"{method} {path}: no answer ({type(e).__name__})") from None
        if st not in ok:
            raise (RailError if 400 <= st < 500 else lost)(f"{method} {path}: HTTP {st}")   # only a 4xx refuses
        try:
            return json.loads(out) if out else {}
        except ValueError:
            raise lost(f"{method} {path}: HTTP {st} with a body that is not JSON") from None

    @staticmethod
    def _pid(paypal_id) -> str:
        if not isinstance(paypal_id, str) or not _PAYPAL_ID.fullmatch(paypal_id):
            raise RailError("bad PayPal invoice id")
        return paypal_id

    def create_draft(self, invoice: dict, debtor: dict, note: str) -> str:
        qa(debtor, note)  # the draft note is printed on PayPal's email: gate it before it exists
        out = self._call("POST", "/v2/invoicing/invoices", build_invoice(invoice, debtor, note), "invoice", ok=(201,))
        return self._pid(out.get("id"))

    def send(self, paypal_id: str, debtor: dict, note: str) -> dict:
        qa(debtor, note)
        return self._call("POST", f"/v2/invoicing/invoices/{self._pid(paypal_id)}/send",
                          {"send_to_recipient": True, "note": note}, "notification", ok=(200, 202))

    def remind(self, paypal_id: str, debtor: dict, note: str) -> None:
        qa(debtor, note)
        self._call("POST", f"/v2/invoicing/invoices/{self._pid(paypal_id)}/remind",
                   {"send_to_recipient": True, "note": note}, "notification", ok=(204,))

    def get(self, paypal_id: str) -> dict:
        return self._call("GET", f"/v2/invoicing/invoices/{self._pid(paypal_id)}")

    def verify_webhook(self, headers: dict, raw_body: bytes, webhook_id: str) -> bool:
        """Ask PayPal to verify the signature. The event is echoed byte for byte (no re-serialization)."""
        low = {k.lower(): v for k, v in headers.items()}
        sig = {k: low.get(h, "") for k, h in _SIG_HEADERS.items()}
        sig["webhook_id"] = webhook_id
        if not all(sig.values()):
            return False
        event = json.loads(raw_body)
        errs = validate({**sig, "webhook_event": event}, "verify_webhook_signature", "notifications_webhooks_v1.json",
                        request=False, open_paths=("$.webhook_event",))
        if any(e.startswith("$.webhook_id") for e in errs):
            raise RailError("webhook_id violates PayPal's spec (configuration)")
        if errs:
            return False  # forged or malformed signature headers: reject without a network call
        prefix = json.dumps(sig)[:-1] + ', "webhook_event": '
        out = self._call("POST", "/v1/notifications/verify-webhook-signature",
                         raw=prefix.encode() + raw_body + b"}")
        return out.get("verification_status") == "SUCCESS"


def book_payment(con: sqlite3.Connection, inv: dict, event_id: str | None = None) -> dict:
    """Book in Settle's append-only ledger what PayPal reports as paid, minus what is already booked.
    Idempotent by state: a duplicate or out-of-order webhook books 0."""
    status = inv.get("status")
    ref = (inv.get("detail") or {}).get("reference")
    if status not in BOOKABLE:
        return {"status": "not_booked", "paypal_status": status, "delta_cents": 0, "invoice_id": ref}
    paid_amount = (inv.get("payments") or {}).get("paid_amount")
    if paid_amount is None:
        raise RailError(f"{status} without payments.paid_amount")
    paid = to_cents(paid_amount)
    if con.in_transaction:
        raise RailError("caller has an open transaction")
    concept = f"recovery_{ref}"
    con.execute("BEGIN IMMEDIATE")  # serializes concurrent webhooks: read-then-insert cannot double-book
    try:
        row = con.execute("SELECT amount_cents, status FROM invoices WHERE id = ?", (ref,)).fetchone()
        if row is None:
            raise RailError("unknown invoice reference")
        if paid > row[0]:
            raise RailError("PayPal reports more than invoiced")
        booked = con.execute("SELECT COALESCE(SUM(amount_cents), 0) FROM ledger WHERE kind = 'earn' AND concept = ?",
                             (concept,)).fetchone()[0]
        delta = paid - booked
        if delta < 0:
            raise RailError("PayPal reports less than already booked (refund?)")
        if delta:
            meta = {"rail": "paypal", "paypal_invoice_id": inv.get("id"), "paypal_status": status,
                    "paypal_event_id": event_id, "invoice_id": ref}
            con.execute("INSERT INTO ledger (ts, kind, concept, amount_cents, metadata_json, is_seed)"
                        " VALUES (?, 'earn', ?, ?, ?, 0)",
                        (datetime.now(timezone.utc).isoformat(), concept, delta, json.dumps(meta)))
        if status in SETTLED and row[1] != "paid":
            con.execute("UPDATE invoices SET status = 'paid', paid_at = ? WHERE id = ?",
                        (datetime.now(timezone.utc).isoformat(), ref))
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return {"status": "booked" if delta else "duplicate", "paypal_status": status, "delta_cents": delta,
            "invoice_id": ref}


def handle_webhook(rail: PayPalRail, con: sqlite3.Connection, headers: dict, raw_body: bytes, webhook_id: str) -> dict:
    event = json.loads(raw_body)
    if event.get("event_type") != "INVOICING.INVOICE.PAID":
        return {"status": "ignored"}
    if not rail.verify_webhook(headers, raw_body, webhook_id):
        return {"status": "rejected"}
    res = event.get("resource") or {}
    pid = (res.get("invoice") or {}).get("id") or res.get("id")  # resource shape unverified: accept both
    if not pid:
        raise RailError("no invoice id in the event resource")
    inv = rail.get(pid)
    ref = (inv.get("detail") or {}).get("reference")
    row = con.execute("SELECT metadata_json FROM invoices WHERE id = ?", (ref,)).fetchone() if isinstance(ref, str) else None
    if inv.get("id") != pid or not points_back(inv, _stored_paypal_id(row[0]) if row else None, ref):
        # Permanent, so a 2xx: a non-2xx would make PayPal retry it 25 times (Ayanami's review of 6a3acd0, notes 3-4).
        # Same rule as sync_paid: the Settle invoice must store this PayPal id and PayPal's must reference it back.
        why = ("PayPal answered another invoice" if inv.get("id") != pid else
               "no Settle invoice with this reference" if row is None else
               "PayPal invoice does not point back to this Settle invoice")
        return {"status": "not_ours", "paypal_invoice_id": pid, "invoice_id": ref if row else None, "delta_cents": 0,
                "why": why}
    return book_payment(con, inv, event_id=event.get("id"))


def still_awaited(rail: PayPalRail, paypal_id: str, ref: str) -> dict:
    """GET the PayPal invoice before a follow-up touch; raise unless it is ours and PayPal still awaits payment."""
    inv = rail.get(paypal_id)
    if not points_back(inv, paypal_id, ref):
        raise RailError("PayPal invoice does not point back to this Settle invoice")
    if inv.get("status") not in AWAITING:
        raise NotAwaiting(f"PayPal no longer awaits payment ({inv.get('status')}): no touch; paypal-sync books it")
    return inv


def sync_paid(rail: PayPalRail, con: sqlite3.Connection) -> list[dict]:
    """Reconcile by GET, for when no webhook can reach Settle (no public URL) or one was missed. For every open
    invoice already sent on PayPal, read the PayPal invoice and book what it reports as paid through book_payment,
    so a payment the webhook already booked books 0. The PayPal invoice must point back to the same Settle invoice
    (same PayPal id, detail.reference = Settle id); otherwise nothing is booked. One failing invoice does not stop
    the others: its error is reported in the result. PayPal's status is kept in the invoice metadata (paypal_status),
    so the decision layer stops planning touches on an invoice PayPal no longer awaits (e.g. CANCELLED)."""
    out = []
    for ref, raw in con.execute("SELECT id, metadata_json FROM invoices WHERE status = 'open' ORDER BY id").fetchall():
        try:
            meta = json.loads(raw or "{}")
        except ValueError:
            meta = {}
        meta = meta if isinstance(meta, dict) else {}
        pid = meta.get("paypal_invoice_id")
        if not (pid and meta.get("paypal_sent")):
            continue
        try:
            inv = rail.get(pid)
            if not points_back(inv, pid, ref):
                raise RailError("PayPal invoice does not point back to this Settle invoice")
            res = book_payment(con, inv)
            if meta.get("paypal_status") != inv.get("status"):   # plan() skips what PayPal no longer awaits
                con.execute("UPDATE invoices SET metadata_json = json_set(COALESCE(metadata_json, '{}'),"
                            " '$.paypal_status', ?) WHERE id = ?", (inv.get("status"), ref))
        except RailError as e:
            res = {"status": "error", "why": str(e), "delta_cents": 0}
        out.append({**res, "invoice_id": ref, "paypal_invoice_id": pid})
    return out
