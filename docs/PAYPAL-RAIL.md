# PayPal rail (Invoicing v2, sandbox) — contract

Status: v0, tested offline against PayPal's spec; not yet run against a live sandbox account.

- **Flow:** `create_draft` (POST /v2/invoicing/invoices, due on receipt, Settle's invoice id in `detail.reference`)
  -> `send` (POST .../send) -> `remind` (POST .../remind, 204). The debtor gate of `skills/settle-qa.md` (consent,
  opt-out, email) runs before each of the three calls. Only `detail.note`, set by `create_draft`, reaches the debtor:
  PayPal ignores the `note` of /send and /remind ("User-provided values for this field will not be honored", spec);
  see "The AI part" below. Whether the reminder email repeats `detail.note` is not verified yet.
- **Payment:** webhook `INVOICING.INVOICE.PAID` ("An invoice is paid, partially paid, or payment is made and is
  pending", PayPal event list). Signature verified by POST /v1/notifications/verify-webhook-signature with the event
  echoed byte for byte; headers that violate the spec are rejected without a call. Then the rail GETs the invoice:
  amounts in the event body are never trusted.
- **Ledger:** `book_payment` books `payments.paid_amount` minus what is already booked for `recovery_<id>`, inside
  BEGIN IMMEDIATE. Duplicates and replays book 0; PAYMENT_PENDING and other states book 0; overpayment, unknown
  reference, missing amount and paid < booked raise. The invoice closes on PAID / MARKED_AS_PAID / PAID_EXTERNAL
  only (PAID_EXTERNAL: "paid through an external system or method outside of the standard PayPal payment flow",
  spec; found by Ayanami's review). Refunds (INVOICING.INVOICE.REFUNDED) are out of scope in v0: after a refund
  the ledger stays high.
- **Guards in code:** sandbox base URL only (live is Enrique's call); PayPal ids must match `[A-Za-z0-9-]{1,64}`;
  credentials never in errors or repr; stdlib only.
- **Not verified yet:** the exact `resource` shape of INVOICING.INVOICE.PAID (the spec types it as an open object;
  the rail accepts `resource.invoice.id` or `resource.id`); the 5 % commission line of the Stripe sidecar is not
  ported (out of scope until Enrique decides the fee model on PayPal).
- **Tests:** `python3 -m unittest discover -s tests -v` (no network; a fake transport plays the sandbox).

## Getting the payment back: webhook route and sync by GET

- **Webhook route:** `POST /paypal/webhook` in the sidecar (`app/paypal_webhook.py`, mounted by `app/sidecar.py`). It
  only moves bytes to `handle_webhook`; PayPal's verification and the GET run in a worker thread, not on the event
  loop. A booked payment is pushed to the dashboard as an `earn` event (`rail: paypal`, commission 0: the fee model on
  PayPal is still Enrique's decision). Answers: 200 for booked, duplicate, not booked, ignored and not ours (a PayPal
  invoice whose Settle invoice does not store its id, or with no Settle invoice: permanent, so PayPal must not retry
  it; the same point-back rule as the sync, Ayanami's notes 3 and 4); 400 for a
  body that is not a JSON object or a signature PayPal does not verify; 503 when PayPal is not configured; 502 when
  the verification, the GET or the booking could not be completed. PayPal (developer.paypal.com/api/rest/webhooks,
  read 2026-10-14 09:36): "Any non-2xx status code will cause PayPal to reattempt delivery up to 25 times over the
  course of 3 days or until it receives a 2xx success code." `book_payment` is one transaction, so a retry never finds
  anything half-booked, and a replay books 0.
  Configuration: `PAYPAL_CLIENT_ID`, `PAYPAL_CLIENT_SECRET` and `PAYPAL_WEBHOOK_ID` (environment or
  `/etc/omen/agentes/paypal-sandbox.env`; `rails/env.py`). The webhook id exists only once a public HTTPS URL is
  registered with PayPal.
- **Without a public URL:** `python3 scripts/paypal-sync.py --db app/settle.db` GETs every open Settle invoice already
  sent on PayPal and books it through the same `book_payment` (`rails/paypal.sync_paid`), so running it after a
  webhook books 0. The PayPal invoice must point back to the same Settle invoice (same PayPal id and
  `detail.reference`) or nothing is booked; one failing invoice does not stop the others. Then `resolve_attempts`
  labels the PayPal touches, which is what P_pay learns from. Refuses before any call without credentials (exit 2).
- **Tests:** `tests/test_paypal_sync.py` (stdlib) and `tests/test_paypal_webhook_route.py` (needs `fastapi` and
  `httpx`; skipped with the reason when they are missing; the sidecar wiring test also needs `stripe`).
- **Not verified yet:** neither the route nor the sync has run against a sandbox account (no credentials yet).

## Decision layer (`rails/decide.py`)

- **Formula:** `EV(a) = P_pay(debtor, channel(a)) x (due - PayPal fee) - cost(a)`. `due` = invoice minus what the
  ledger already booked. The fee is PayPal's published US "Invoicing Transaction Rates" (paypal.com/us/business/
  paypal-business-fees, read 2026-10-14): 3.49% + 0.49 USD for PayPal Checkout (default), 2.99% card, 4.99% Pay Later,
  1% ACH capped at $10.00, +1.50% international. Rounding to the cent (half up) is ours.
- **Touches:** the first one is always the PayPal invoice (free; it is the pay link). After that, per invoice, one of
  `paypal_remind` (free), `sms` ($0.08) or `voz` ($1.20), chosen jointly across invoices so that the paid ones fit
  the run's budget (default $0: free touches only). The allocation is an exact multiple-choice knapsack in whole
  cents, checked against brute force on 300 random instances; ties go to the cheaper touch within an invoice (not
  across invoices: with equal total EV the knapsack may spend more than needed; Ayanami's review, note 3).
- **Paid touches (sms, voz):** carried out by the Twilio skills (`skills/settle-place-call.md`; the sms skill is not in
  the repo yet), but `execute` records the touch in `attempts` before the handoff (cost from `COST_CENTS`, outcome
  open, `rail: handoff`, `handoff: pending`), after re-checking opt-out, consent and phone on fresh data, and returns
  its `attempt_id`. So the 7-day cadence holds for every channel (Ayanami's review of f3de998). The skill reports the
  result with `scripts/paypal-handoff.py --attempt <id> --done | --not-done` (`confirm_handoff`). Only a handoff
  confirmed as placed can be credited with a payment; one reported not placed, or never confirmed within the window,
  ends `not_placed` and P_pay does not count it; an unconfirmed handoff holds the previous touch's window open until
  it is confirmed (Ayanami's review of 6a3acd0, case B).
- **No touch on what PayPal no longer awaits:** before a reminder, an sms or a call, `execute` GETs the PayPal
  invoice and stops unless it points back to the Settle invoice and its status is SENT, UNPAID or PARTIALLY_PAID (the
  three of the spec's 16 whose description says the payer still owes; a test pins the 16, so a new state fails the
  suite). `paypal-plan.py --execute` runs the sync first, and the sync keeps PayPal's status in the invoice metadata,
  so `plan` skips a CANCELLED invoice (Ayanami's review of 6a3acd0, cases A and C).
- **No data, no spend:** a paid touch needs at least 5 resolved attempts on that channel for that debtor.
- **Loss avoided:** a paid touch with EV < 0 is refused and listed with its expected loss.
- **Cadence:** one touch per invoice per 7 days (this repo's policy, not a PayPal rule), in `plan` and again in
  `execute`, under SQLite's write lock (`BEGIN IMMEDIATE`) so two overlapping `--execute` runs touch an invoice once:
  an sms/voz handoff re-reads the touches and any live `paypal_claim` right before its INSERT; a send or reminder
  first claims the invoice (`paypal_claim` in its metadata) and, in the same transaction, writes its touch as
  pending (`claim: pending`), and only then calls PayPal (Ayanami's review of 9f42d80, (1)). A good call marks the
  touch real and releases the claim. A failed call always releases the claim; it deletes the pending touch only
  when no email can have reached the debtor: the error came before the emailing POST (/send, /remind), or that
  POST was refused for sure (a 4xx, or a check that stopped it before it left). An emailing POST with no definite
  answer (`rails.paypal.Ambiguous`: no answer, a 5xx, an unexpected status or body) may have emailed the debtor,
  so its touch stays pending: it holds the 7-day cadence and is never credited (Asuka's review of R1-R4, H1:
  before, a lost answer deleted it and the next run, a minute later, emailed the debtor again). A GET never is
  ambiguous, and a draft whose creation got no answer never emailed anyone. The price: if that POST really
  failed, the next touch waits 7 days. A claim left by a
  run that died stops other runs for 15 minutes, with its time in the error, and is then replaced (a stored draft is
  reused; a draft created but not stored stays unsent in PayPal). Its pending touch is not: Settle cannot tell
  whether that POST went out, so the touch holds the 7-day cadence (no second email when the write after a good POST
  fails, hole 3a) and is never credited (`not_placed` once its window passes). The price: a run that dies before its
  POST delays that invoice's next touch by 7 days. For a send, PayPal itself settles the doubt: when the stored
  draft is reused, the send GETs it first and, if PayPal no longer has it as DRAFT, marks `paypal_sent` from that
  answer without a second /send (what PayPal answers to one is not measured) and adds no touch when an earlier one
  holds the cadence (`already_sent`; only an earlier PayPal send counts, not an email from another path); if none does
  (sent outside Settle), its pending touch stays and holds it.
  `paypal-sync` then sees the invoice again; `paypal-sync` skips it only until then. Measured with threads and a fake PayPal, and with two
  OS processes in the review rounds (tools outside the repo). Opt-out, missing consent or missing email block everything, PayPal's own email included; the QA gate
  re-runs on fresh debtor data before every PayPal call. A draft left by a failed send is reused, never duplicated.
- **Learning:** `resolve_attempts` labels PayPal touches and confirmed handoffs `paid` / `no_answer` by last-touch
  attribution with a fixed 7-day window; `P_pay` counts resolved attempts only, never `not_placed`. A PayPal touch
  still pending (its run never recorded the POST) is treated like an unconfirmed handoff.
  `scripts/paypal-sync.py` runs it after booking. Limit: a payment is booked when the webhook or the sync sees it, not
  at PayPal's payment time (Ayanami's note 2; `payment_date` in the spec has no time of day); `--execute` syncs first,
  so the lag is at most one run.
- **CLI:** `python3 scripts/paypal-plan.py --demo` (labeled demo data, no network) · `--db app/settle.db` (plan only)
  · `--execute` (sandbox only; needs `PAYPAL_CLIENT_ID` / `PAYPAL_CLIENT_SECRET`; refuses with demo data).
- **Not verified yet:** whether the sandbox reports fees; PayPal's own fee rounding; the sms/voz costs are the June
  figures of `scripts/settle-decide.py`.

## The AI part: the invoice note (`rails/note.py`)

- **Where text reaches the debtor.** PayPal's spec (vendor/paypal/invoicing_v2.json): `detail.note` is "A note to the
  invoice recipient. Also appears on the invoice notification email."; the `note` of /send and /remind is not:
  "User-provided values for this field will not be honored and the note will always be defaulted to a system-defined
  value." So the model drafts one text per invoice, `detail.note`, when the draft is created. A reused draft, a send
  or a reminder get the template and no model call (`note_for_decision`).
- **Model:** `claude-haiku-5-5` over the Messages API (`anthropic-version: 2023-06-01`), stdlib HTTP. Ids, version and
  prices read on platform.claude.com on 2026-10-14 (models overview, versioning, pricing). It receives only the
  debtor's name, the invoice id, the amount and the days overdue, never the email or phone.
- **Gate (deterministic):** complete (`stop_reason` end_turn), at most 600 characters, and three sentences verbatim:
  the AI disclosure with the business name, the amount in its frame `Su factura <id> por $<amount> USD` / `Your
  invoice <id> for $<amount> USD`, and the opt-out as the last sentence; the invoice id must be there. After removing
  those (the amount frame once), the facts (names with word boundaries, the invoice id) and the days overdue once and
  only in their frame `lleva <n> días vencida` / `is <n> days overdue`, a fact's digits in any other role (a deadline,
  a charge) are rejected (Ayanami's review of 75ed48d, block 1), and what is left may hold no invisible, fullwidth or
  look-alike character (block 2), no digit, no number word (es/en: cardinals,
  percent, ordinals, half, dozen), no deadline, day, weekday, discount, fee or offer word, no threat or pressure word
  (with the Spanish mirror: cobranza, despacho, judicial, juicio, juzgado, tribunal, Círculo de Crédito, historial
  crediticio, reporte), no second AI disclosure, and no link, email or domain (links also checked without format
  chars and in NFKC). The word checks are lists, so the
  honest claim is "every digit and every listed word", not "every number". A rejected draft, an HTTP error, a timeout
  or no key send the fixed template, which passes the same gate; if even the template fails, nothing is sent. Opt-out
  or missing consent block before any model call. Then `rails.paypal.qa` runs again and the body is validated against
  PayPal's spec. (Ayanami's review of faf6a49: her 31 probes are tests in `tests/test_note.py`.)
- **Not built: reading a reply.** The note says "reply STOP", but nothing in rails/, app/ or scripts/ reads replies to
  a PayPal invoice email (Ayanami's review of faf6a49, note 4). Fine for the sandbox demo; before a real debtor,
  someone has to read and record them (`debtors.opt_out`).
- **The agent pays for its words:** every billed call (HTTP 200 with usage), accepted or rejected, is a `spend` row
  in the ledger; the running total of note inference is exactly `-ceil(micro-dollars / 10,000)` cents, checked on
  300 random calls. Haiku 5.5: $0.10 / MTok in and $0.50 / MTok out up to 100,000 prompt tokens.
- **CLI:** `scripts/paypal-plan.py --execute` uses Claude when `ANTHROPIC_API_KEY` is set (environment or
  `/etc/omen/agentes/anthropic.env`); without it, the template. Tests: `tests/test_note.py` (a fake transport plays
  the Messages API; no network).
- **Not verified yet:** a live call (no key on the box yet); how often Haiku's drafts pass the gate; how PayPal
  renders `detail.note` in the email.
