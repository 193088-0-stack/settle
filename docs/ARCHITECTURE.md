# Settle — Architecture

## Design goal

An accounts-receivable agent that is accountable for its own economics. Every action it takes
costs money (voice minutes, TTS, SMS, LLM inference) and every recovery earns money. Both sides
hit the same append-only ledger, so the agent can be asked a question most agents cannot answer:
*was this action worth taking?*

That question is what makes the agent decide to **skip** outreach — the behavior the whole design
is built around.

## Components

| Component | Responsibility |
|---|---|
| **Agent core** | Runs the loop and loads skills on demand from `skills/*.md` — one file per capability, so a step can be changed without touching the others. |
| **Decision skill** (`skills/settle-prioritize.md`) | The brain. For each invoice, computes expected recovery per channel against that channel's cost, and returns a ranked action plan — or a skip. The **only** place a channel is chosen. |
| **Messaging skills** | `settle-draft-message` (AI disclosure + opt-out always included), `settle-send-email` (Resend), `settle-place-call` (Twilio + ElevenLabs voice). |
| **QA skill** (`settle-qa.md`) | Gate before anything leaves the system: consent on file, disclosure present, amount correct. A message that fails QA is not sent. |
| **Ledger skill** (`settle-ledger.md`) | Records every **spend** (Twilio, ElevenLabs, inference) and every **earn** (Stripe webhook). Exposes the running P&L. |
| **Sidecar** (`app/sidecar.py`, FastAPI) | Verifies Stripe webhook signatures, writes earns to the ledger, streams live updates to the dashboard over SSE, and serves TwiML audio for voice calls. |
| **Egress sandbox** (`policy.yaml` + `security/`) | Docker + squid forward proxy. The agent's container has no default route out — only the hosts declared in `policy.yaml` are reachable. See [`../security/README.md`](../security/README.md). |

## The decision

Not an `if`. For each debtor `d` and channel `c ∈ {email, sms, voice}`:

```
value(d, c) = amount(d) × P_pay(d, c, days_overdue) − cost(c)

choose c* = argmax value(d, c)
if max value < 0  →  SKIP paid outreach (free email only)
```

`P_pay` is estimated from the `attempts` table — historical outcomes of previous contact attempts —
not from a hardcoded heuristic. Channel costs are roughly `voice ≈ $1.20`, `sms ≈ $0.08`,
`email ≈ $0.001`, plus metered inference.

The consequence: a small invoice on a long-overdue debtor makes `value(voice) < 0`, so the agent
downgrades to email and books the loss it avoided. Margin is protected by the agent, not by a human
watching it.

## Data flow (one cycle)

```
        seeded ledger (SQLite)
                │
                ▼
        [ scan-overdue ]  ── reads invoices + debtors (consent / opt-out flags)
                │
                ▼
        [ prioritize ]  ── value(d,c) per channel, from empirical P_pay
                │
        ┌───────┴────────┐
   profitable        not profitable
        │                 │
        ▼                 ▼
     [ qa ] ──▶ email / sms / voice call      free email only
        │       (AI disclosure + opt-out)     (loss avoided, recorded)
        │
        ▼
   debtor pays via Stripe (live mode)
        │
        ▼
   webhook ─▶ signature verified ─▶ ledger: +recovered, +commission
        │
        ▼
   P&L updates over SSE ─▶ funds the next collection
```

## Storage

SQLite, append-only ledger pattern — the `ledger` table is never `UPDATE`d or `DELETE`d.

| Table | Holds |
|---|---|
| `invoices` | Amount, due date, status. |
| `debtors` | Contact details plus `consent` / `opt_out` — checked before every outbound message. |
| `ledger` | Every earn and every spend, append-only. The source of truth for the P&L. |
| `attempts` | Historical contact outcomes. This is what `P_pay` is estimated from. |

## Security boundary

The agent runs behind an egress allowlist enforced at the network layer: `policy.yaml` declares the
hosts it may reach, `security/generate-squid-conf.py` compiles that into a squid config, and the
container's only route out is through the proxy. A request to any undeclared host gets a 403 —
reproducible with `scripts/demo-403.sh`.

This is host-level (not verb-level) enforcement, which is the honest limit for HTTPS traffic: the
proxy can see *who* the agent is talking to, not *what* it is saying. `security/README.md` explains
why.

## Scope of the demo data

The business, its debtors and their invoices are **seeded demo data** (`scripts/seed_history.py`) —
self-owned and consenting, not third parties. The economics engine, the Stripe integration (live
mode, real webhook, real commission), the voice pipeline and the egress sandbox are real and run as
described. Nothing in this repo simulates a payment.
