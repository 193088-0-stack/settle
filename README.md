# Settle

An accounts-receivable agent that chases overdue B2B invoices by email, SMS or voice call, and skips the outreach when it would cost more than it can recover.

Most collection bots send more messages when a debtor does not pay. An agent that spends real money on every action needs a reason to stop: left alone, an LLM with a phone API will place a $1.20 voice call to chase a $40 invoice. Settle prices every action first, from the outcomes of past attempts, and downgrades the channel or sends nothing paid when the expected value is negative. It also pays its own usage (Twilio, ElevenLabs, LLM inference) from a ledger and takes a Stripe commission on what it recovers.

## Quickstart

Needs Python 3.11 or newer. No API keys: this runs the decision engine on seeded demo data. Run it from the repo root.

```bash
git clone https://github.com/Enrique-Omen/settle && cd settle
python3 -c "import sqlite3; sqlite3.connect('app/settle.db').executescript(open('app/schema.sql').read())"
python3 scripts/seed_history.py app/settle.db
echo SETTLE_EVENT_TOKEN=local > .env
python3 scripts/settle-decide.py
```

The script prints a per-debtor plan. For a $40 invoice, the voice call loses money, so the agent downgrades:

```
[DBT-SOL] Abarrotes El Sol  (factura INV-0125, $40.00 USD)
    voz    P_pago=0.0200  cost=$1.200  valor=$-0.4000
    sms    P_pago=0.0200  cost=$0.080  valor=$+0.7200
    email  P_pago=0.0400  cost=$0.001  valor=$+1.5990 <== CHOSEN
    >>> CHOSEN: email (downgraded_from=voz)
```

Without a running sidecar or an NVIDIA key, the script uses a fixed sentence instead of a model-written one and prints a connection error when it tries to post events. The plan above is not affected.

**Status:** a hackathon project, built solo in about a week for Hermes Agent, Accelerated Business (NVIDIA, Stripe, Nous Research, June 2026). It did not place. The debtors, invoices and attempt history are seeded demo data. The economics engine, the Stripe webhook handling and the egress sandbox are the parts worth reading.

## The decision

For each debtor `d` and channel `c ∈ {email, sms, voice}`:

```
value(d, c) = amount(d) × P_pay(d, c, days_overdue) − cost(c)

choose c* = argmax value(d, c)
if max value < 0  →  skip paid outreach (free email only)
```

`P_pay` comes from the `attempts` table - real historical outcomes of previous contact attempts -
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
| **Decision skill** | Per-channel unit economics from empirical attempt data - the only place a channel is chosen or skipped |
| **QA gate** | Consent on file, AI disclosure present, amount correct - checked *before* anything is sent |
| **Sidecar** (`app/sidecar.py`) | FastAPI: verifies Stripe webhook signatures, updates the ledger, pushes live P&L over SSE, serves TwiML audio |
| **Egress sandbox** (`policy.yaml` + `security/`) | Docker + squid proxy on an isolated network - the agent's container has **no default route out** except through the allowlist |
| **Storage** | SQLite, append-only ledger: `invoices`, `debtors` (consent/opt-out), `ledger` (earn/spend), `attempts` (outcomes → `P_pay`) |

The sandbox is not a mock. `policy.yaml` is the source of truth: every allowed host becomes a squid
ACL, and `network.default: deny` becomes the deny rule. A request to any undeclared host gets a real
403 - reproduce it with `scripts/demo-403.sh`. Host-level (not verb-level) enforcement is the honest
limit for HTTPS traffic, and [`security/README.md`](security/README.md) explains why.

## Stack

Python 3.11 · FastAPI + SSE · SQLite · Stripe (live mode, Connect/Checkout) · Twilio (voice) ·
ElevenLabs (TTS) · Resend (email) · NVIDIA Nemotron via NIM · Docker + squid (egress sandbox).

## Run the full stack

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
choose a channel - and downgrade one debtor to email because the voice call doesn't pay for itself.

## Compliance

Settle chases a business's **own** invoices, **B2B only**, with prior consent on file. Every message
opens with an AI disclosure and offers an opt-out, and the QA gate blocks any message missing them.
That is first-party, consent-based follow-up - outside the FDCPA/TCPA regime that governs
third-party consumer debt collection.

## Scope of the demo data

The business, its debtors and their invoices are **seeded demo data**
([`scripts/seed_history.py`](scripts/seed_history.py)) - self-owned and consenting, not third
parties. The economics engine, the Stripe integration (live mode, real webhook, real commission),
the voice pipeline and the egress sandbox are real. Nothing here simulates a payment.

## Docs

[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) · [`docs/RISKS.md`](docs/RISKS.md) ·
[`security/README.md`](security/README.md)
