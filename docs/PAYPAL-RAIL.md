# PayPal rail (Invoicing v2, sandbox) — contract

Status: v0, tested offline against PayPal's spec; not yet run against a live sandbox account.

- **Flow:** `create_draft` (POST /v2/invoicing/invoices, due on receipt, Settle's invoice id in `detail.reference`)
  -> `send` (POST .../send) -> `remind` (POST .../remind, 204). The note is printed on PayPal's email, so the QA gate
  of `skills/settle-qa.md` (consent, opt-out, AI disclosure, opt-out text) runs before each of the three calls.
- **Payment:** webhook `INVOICING.INVOICE.PAID` ("An invoice is paid, partially paid, or payment is made and is
  pending", PayPal event list). Signature verified by POST /v1/notifications/verify-webhook-signature with the event
  echoed byte for byte; headers that violate the spec are rejected without a call. Then the rail GETs the invoice:
  amounts in the event body are never trusted.
- **Ledger:** `book_payment` books `payments.paid_amount` minus what is already booked for `recovery_<id>`, inside
  BEGIN IMMEDIATE. Duplicates and replays book 0; PAYMENT_PENDING and other states book 0; overpayment, unknown
  reference, missing amount and paid < booked raise. The invoice closes on PAID / MARKED_AS_PAID only.
- **Guards in code:** sandbox base URL only (live is Enrique's call); PayPal ids must match `[A-Za-z0-9-]{1,64}`;
  credentials never in errors or repr; stdlib only.
- **Not verified yet:** the exact `resource` shape of INVOICING.INVOICE.PAID (the spec types it as an open object;
  the rail accepts `resource.invoice.id` or `resource.id`); the 5 % commission line of the Stripe sidecar is not
  ported (out of scope until Enrique decides the fee model on PayPal).
- **Tests:** `python3 -m unittest discover -s tests -v` (no network; a fake transport plays the sandbox).
