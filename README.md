# Settle

**An autonomous accounts-receivable agent that collects overdue invoices, and knows when not to.**

<p>
  <img alt="Python" src="https://img.shields.io/badge/Python-3.12-3776ab?style=flat-square&logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-SSE-009688?style=flat-square&logo=fastapi&logoColor=white">
  <img alt="PayPal" src="https://img.shields.io/badge/PayPal-Invoicing_v2_·_sandbox-003087?style=flat-square&logo=paypal&logoColor=white">
  <img alt="Claude" src="https://img.shields.io/badge/Claude-invoice_notes-d97757?style=flat-square&logo=anthropic&logoColor=white">
  <img alt="Stripe" src="https://img.shields.io/badge/Stripe-June_rail-635bff?style=flat-square&logo=stripe&logoColor=white">
  <img alt="Twilio" src="https://img.shields.io/badge/Twilio-voice-f22f46?style=flat-square&logo=twilio&logoColor=white">
  <img alt="Sandbox" src="https://img.shields.io/badge/egress-allowlisted-2f855a?style=flat-square&logo=docker&logoColor=white">
  <img alt="License" src="https://img.shields.io/badge/license-MIT-4a5568?style=flat-square">
</p>

## PayPal AI Hackathon: run the demo

Settle collects overdue invoices through PayPal Invoicing v2: it decides per invoice whether a touch is worth its cost
(expected value, with PayPal's fee and a budget), sends the PayPal invoice with a short AI-disclosed note, books the
payment from PayPal's webhook once, and learns from what got paid. The demo plays that whole flow in under a second.

```bash
git clone -b paypal-dashboard https://github.com/Enrique-Omen/settle && cd settle
python3 scripts/demo-paypal.py    # standard library only (tested on Python 3.12): no pip, no PayPal account, no network
```

It prints each step with its amounts: the plan (EV per touch, the touch chosen, the expected loss avoided on what it
refuses), `create_draft` and `send`, an `INVOICING.INVOICE.PAID` webhook (a signature PayPal does not verify is
rejected, a verified one books once, a replay books 0), and a sync that re-reads the invoices still open and books
nothing more. The last lines give the path of the SQLite DB it created.

- **Fake:** PayPal's answers (`rails/fake_paypal.py`, the same fake the tests use), the clock (the first touches are
  played 8 days ago so a second touch is due), the seeded debtors and history (`scripts/seed_history.py`, simulated and
  labeled), and the AI note: in this mode it is the fixed template, no model is called.
- **Real:** the rest of Settle's code that decides, gates, sends and books (`rails/`, except `rails/fake_paypal.py`),
  run against a real SQLite DB. The debtor emails of the seed are replaced by `@example.com` addresses.
- **`--sandbox`:** `python3 scripts/demo-paypal.py --sandbox` uses a real PayPal sandbox account instead of the fake.
  It reads the sandbox client id and client secret from the environment or from
  `/etc/omen/agentes/paypal-sandbox.env` (names in `rails/env.py`) and exits with code 2 and a message if they are
  missing. It refuses (exit 2) before any call if a debtor to invoice is not on `@example.com`. It sends the first
  touches only; a sandbox buyer pays by hand, then `scripts/paypal-sync.py --db <path>` books it. The note is the fixed
  template; add `--ai` (needs an Anthropic key, otherwise exit 2) to have Claude draft it behind the deterministic gate.
- **Status:** not yet run against a live sandbox account. The rail is tested offline against PayPal's published spec;
  see `docs/PAYPAL-RAIL.md` for what is not verified.
- **Dashboard:** see "For judges" below. It needs `fastapi` and `uvicorn` (`requirements.txt`); `stripe` only for the Stripe webhook.
- **Tests:** `.venv/bin/python -m unittest discover -s tests` (after the install below; with only the standard library the
  web tests skip).

## For judges: see the dashboard in 3 commands

From a clean clone (Python 3.11 or newer). Nothing leaves the machine: no PayPal account, no keys. Chart.js 4.4.0 (MIT) is vendored in `app/static/`, so the page works offline too.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python scripts/demo-paypal.py --db demo.db
SETTLE_DB=demo.db .venv/bin/uvicorn sidecar:app --app-dir app --port 8444
```

Open <http://127.0.0.1:8444>. The "PayPal Invoicing v2" table lists each invoice with its PayPal state (draft, sent or paid),
the decision Settle recorded (action, reason, expected value after PayPal's fee) and the expected loss it avoided by not
sending; the "booked (lifetime)" and "revenue 7d" figures come from the payment confirmed by the verified webhook. The PayPal answers are the fake
described above and the debtors are simulated seed data. The charts of the last 30 days are an illustration, not data from this DB.
`curl http://127.0.0.1:8444/api/paypal` returns the same table as JSON. `--db` must not exist: delete `demo.db` to run again.
The "policy guardrails" badge refers to the June egress sandbox (`security/`), which this path does not run.

Most collection bots send more messages when a debtor doesn't pay. Settle does the opposite: it
prices every action before taking it. It chases overdue B2B invoices by email, SMS or AI voice call,
pays for its own usage (Twilio, ElevenLabs, LLM inference) out of a live ledger, and takes a real
success commission through Stripe. When contacting a debtor is expected to cost more than it
recovers, **it downgrades the channel or skips the outreach entirely** and books the loss it
avoided.

We built the first version in June 2026 for **Hermes Agent: Accelerated Business**, a hackathon by
NVIDIA × Stripe × Nous Research. For the PayPal AI Hackathon (October 2026) we
added the PayPal Invoicing v2 rail, its demo and the dashboard card (see "PayPal AI Hackathon" above).
The sections below describe the June version (Stripe, Twilio); the economics engine and the egress
sandbox are the parts worth reading.

## Why it exists

An agent that spends real money on every action needs a reason to stop. Give an LLM a list of
overdue invoices and a phone API and it will happily burn $1.20 of voice call chasing a $40
invoice that was never going to be paid. Settle makes the spend/recover tradeoff an explicit,
auditable calculation instead of an emergent behavior: the same ledger that pays its bills is the
one it consults before acting.

## The decision

For each debtor `d` and channel `c ∈ {email, sms, voice}`:

```
value(d, c) = amount(d) × P_pay(d, c, days_overdue) − cost(c)

choose c* = argmax value(d, c)
if max value < 0  →  skip paid outreach (free email only)
```

`P_pay` comes from the `attempts` table (real historical outcomes of previous contact attempts),
not a hardcoded heuristic. Costs run roughly `voice ≈ $1.20`, `sms ≈ $0.08`, `email ≈ $0.001`,
plus metered inference. It's a formula, not an `if`: when the numbers say a voice call loses money,
the agent doesn't place it.

## How the loop closes

```
overdue invoices ──▶ [scan] ──▶ [prioritize: expected recovery vs. channel cost]
                                             │
                           profitable ───────┴─────── not profitable
                               │                            │
                         [QA gate] ──▶ send / call     free email only
                         consent ·                   (loss avoided, recorded)
                         AI disclosure ·
                         opt-out · amount
                               │
                               ▼
                     debtor pays via Stripe (live mode)
                               │
                               ▼
                   webhook ──▶ signature verified ──▶ ledger
                               │                (+recovered, +commission)
                               ▼
                     P&L updates live over SSE ──▶ funds the next collection
```

## Architecture

| Layer | Role |
|---|---|
| **Agent core** | Runs the loop; loads on-demand skills (`skills/*.md`), one file per capability |
| **Decision skill** | Per-channel unit economics from empirical attempt data; the only place a channel is chosen or skipped |
| **QA gate** | Consent on file, AI disclosure present, amount correct, checked *before* anything is sent |
| **Sidecar** (`app/sidecar.py`) | FastAPI: verifies Stripe webhook signatures, updates the ledger, pushes live P&L over SSE, serves TwiML audio |
| **Egress sandbox** (`policy.yaml` + `security/`) | Docker + squid proxy on an isolated network; the agent's container has **no default route out** except through the allowlist |
| **Storage** | SQLite, append-only ledger: `invoices`, `debtors` (consent/opt-out), `ledger` (earn/spend), `attempts` (outcomes → `P_pay`) |

The sandbox is not a mock. `policy.yaml` is the source of truth: every allowed host becomes a squid
ACL, and `network.default: deny` becomes the deny rule. A request to any undeclared host gets a real
403; reproduce it with `scripts/demo-403.sh`. Host-level (not verb-level) enforcement is the honest
limit for HTTPS traffic, and [`security/README.md`](security/README.md) explains why.

## Stack

Python 3.11 · FastAPI + SSE · SQLite · Stripe (live mode, Connect/Checkout) · Twilio (voice) ·
ElevenLabs (TTS) · Resend (email) · NVIDIA Nemotron via NIM · Docker + squid (egress sandbox).

## Quick start

```bash
git clone https://github.com/Enrique-Omen/settle && cd settle
python3 -m venv .venv && .venv/bin/pip install fastapi uvicorn stripe

cat > .env <<'ENV'
STRIPE_SECRET_KEY=<YOUR_STRIPE_KEY>
STRIPE_WEBHOOK_SECRET=<YOUR_STRIPE_WEBHOOK_SECRET>
TWILIO_ACCOUNT_SID=<YOUR_TWILIO_SID>
TWILIO_AUTH_TOKEN=<YOUR_TWILIO_TOKEN>
ELEVENLABS_API_KEY=<YOUR_ELEVENLABS_KEY>
RESEND_API_KEY=<YOUR_RESEND_KEY>
NVIDIA_API_KEY=<YOUR_NVIDIA_NIM_KEY>
ENV

sqlite3 app/settle.db < app/schema.sql       # schema
python3 scripts/seed_history.py              # demo business, debtors, attempt history
.venv/bin/uvicorn sidecar:app --app-dir app --port 8444
```

Point a Stripe webhook (`payment_intent.succeeded`, `charge.succeeded`) at
`https://<YOUR_DOMAIN>/webhook`, then run `scripts/settle-decide.py` to see the decision engine
choose a channel, and downgrade one debtor to email because the voice call doesn't pay for itself.

## Compliance

Settle chases a business's **own** invoices, **B2B only**, with prior consent on file. Every message
opens with an AI disclosure and offers an opt-out, and the QA gate blocks any message missing them.
That is first-party, consent-based follow-up, outside the FDCPA/TCPA regime that governs
third-party consumer debt collection.

## Scope of the demo data

The business, its debtors and their invoices are **seeded demo data**
([`scripts/seed_history.py`](scripts/seed_history.py)), self-owned and consenting, not third
parties. The economics engine, the Stripe integration (live mode, real webhook, real commission),
the voice pipeline and the egress sandbox are real. In the June Stripe rail nothing simulates a payment; the PayPal demo above runs on the local fake described in "run the demo".

## Docs

[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) · [`docs/RISKS.md`](docs/RISKS.md) ·
[`security/README.md`](security/README.md)
