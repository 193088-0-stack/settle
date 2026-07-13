# Settle — Risk register

Settle was built under a hard deadline against three dependencies that could each disappear on the
day (a preview sandbox, a preview model, a live payment path). Rather than hoping, each risk got a
fallback ladder written down before the build started. This file is that register, kept as-is
because the fallbacks are what actually shipped.

## Risks and fallbacks

| # | Risk | Impact | Fallback / mitigation |
|---|---|---|---|
| **R1** | Managed agent sandbox unavailable | High — removes the security layer | Build the boundary myself: Docker + squid egress allowlist compiled from `policy.yaml`, enforced at the network layer. Demonstrate a real 403 to a non-allowlisted host. **This is the path that shipped** — see [`../security/README.md`](../security/README.md). |
| **R2** | Preview LLM unavailable | High | Swap the reasoning model; keep metered inference cost flowing into the ledger either way. The economics engine is model-agnostic. |
| **R3** | Payment tooling region-locked (US-only) | Low | Off the critical path. The earn goes through standard Checkout/Connect, which is not region-locked for this use. |
| **R4** | Voice call degrades (latency, robotic TTS, dropped) | Medium | Pre-recorded backup takes; the real payment is captured independently of the call. |
| **R5** | Live Stripe webhook never arrives (TLS/endpoint) | **Critical** — the webhook *is* the earn | Test early with a $1 charge; terminate TLS at the tunnel; rely on Stripe's retries. If it still fails → R5b. |
| **R5b** | Stripe Connect not wired in time | Medium | Direct Checkout to the agent's account, booked as commission. The earn stays real; only the split is deferred. |
| **R6** | Build overruns the deadline | High | Cut by levels (see [`ARCHITECTURE.md`](ARCHITECTURE.md)): 1) real earn + live P&L, 2) the skip decision, 3) voice, 4) sandbox. Every level is shippable on its own. |
| **R7** | "The earn is fake" | **Critical** — it is the whole claim | Live mode only, real webhook, real commission. Demo data is declared as demo data. No test-mode payments, anywhere. |
| **R8** | Debt-collection compliance (FDCPA/TCPA) | Medium | B2B, first-party, consent-based, AI disclosure + opt-out in every message, enforced by the QA gate before send. |

## Kill criteria

Decided in advance, so they could be acted on without agonizing:

- **No real payment moving the P&L → stop everything else and fix the payment path.** The earn is
  the heart; a demo without it is not worth polishing.
- **Sandbox and preview model both unavailable → keep going.** The economic loop (earn → decide →
  act) does not depend on either. Take the fallbacks and say so plainly.
- **Voice unavailable, even pre-recorded → still shippable.** Voice is the wow, not the foundation.

## Decisions made

- Earn via `application_fee_amount` (Checkout direct as fallback) — **always live, never test.**
- Channel choice by a visible unit-economics formula, not an `if`. If the agent cannot justify the
  spend, it does not spend.
- Legal framing fixed as B2B + consent + disclosure before any outbound message was drafted.
