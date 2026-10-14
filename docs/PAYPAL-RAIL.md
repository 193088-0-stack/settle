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

## Decision layer (`rails/decide.py`)

- **Formula:** `EV(a) = P_pay(debtor, channel(a)) x (due - PayPal fee) - cost(a)`. `due` = invoice minus what the
  ledger already booked. The fee is PayPal's published US "Invoicing Transaction Rates" (paypal.com/us/business/
  paypal-business-fees, read 2026-10-14): 3.49% + 0.49 USD for PayPal Checkout (default), 2.99% card, 4.99% Pay Later,
  1% ACH capped at $10.00, +1.50% international. Rounding to the cent (half up) is ours.
- **Touches:** the first one is always the PayPal invoice (free; it is the pay link). After that, per invoice, one of
  `paypal_remind` (free), `sms` ($0.08) or `voz` ($1.20), chosen jointly across invoices so that the paid ones fit
  the run's budget (default $0: free touches only). The allocation is an exact multiple-choice knapsack in whole
  cents, checked against brute force on 300 random instances; ties go to the cheaper touch.
- **No data, no spend:** a paid touch needs at least 5 resolved attempts on that channel for that debtor.
- **Loss avoided:** a paid touch with EV < 0 is refused and listed with its expected loss.
- **Cadence:** one touch per invoice per 7 days (this repo's policy, not a PayPal rule), in `plan` and again in
  `execute`. Opt-out, missing consent or missing email block everything, PayPal's own email included; the QA gate
  re-runs on fresh debtor data before every PayPal call. A draft left by a failed send is reused, never duplicated.
- **Learning:** `resolve_attempts` labels PayPal touches `paid` / `no_answer` by last-touch attribution with a fixed
  7-day window; `P_pay` counts resolved attempts only.
- **CLI:** `python3 scripts/paypal-plan.py --demo` (labeled demo data, no network) · `--db app/settle.db` (plan only)
  · `--execute` (sandbox only; needs `PAYPAL_CLIENT_ID` / `PAYPAL_CLIENT_SECRET`; refuses with demo data).
- **Not verified yet:** whether the sandbox reports fees; PayPal's own fee rounding; the sms/voz costs are the June
  figures of `scripts/settle-decide.py`.
