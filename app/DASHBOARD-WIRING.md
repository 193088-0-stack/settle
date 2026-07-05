# DASHBOARD-WIRING.md

Scope: `dashboard.html` only (per instructions). `sidecar.py` was read-only, not modified.

## What changed

1. **`chart-cost` (moat curve) — now live.** On every `earn` SSE event, `updateCostChart()`
   pushes `ev.cost_per_recovery_7d` (exact field from `sidecar.py`'s `broadcast({...})` in the
   Stripe webhook handler) onto `chartCost`, keeping the last 30 points. Skips the push if the
   value is `null` (sidecar returns `None` when there's no 7d revenue yet — see
   `cost_per_recovery_7d()` in sidecar.py). The seeded 30-day curve from `loadHistoricalCharts()`
   is untouched; live points now append after it.

2. **Recurring bills — total now live.** `init` SSE payload only carries a single total
   (`recurring_monthly_usd`), no per-item breakdown exists server-side. Added a 4th row
   `#bills-total-amt` ("Total (live)") that is populated from `init`; the three itemized labels
   (Twilio/Tailscale/ElevenLabs) stay static as instructed.

3. **`#decision` card — wired.** Was `display:none` with hardcoded 3-option markup and never
   toggled. Replaced with a dynamic table (`#decision-title`, `#decision-tbody`,
   `#decision-caption`) built from the `decision` event's `options[]` array. Chosen row
   highlighted green, negative `valor_usd` styled red, chosen positive styled bold green.
   Caption reads "Bajó de {downgraded_from} → {chosen}...". `.show` class added on the event,
   never auto-hidden (stays visible until next decision).

4. **New handlers added** (`guardrail`, `spend` display, `decision`) — all routed through one
   `handleEvent(ev)` function used by both the real `EventSource.onmessage` and `window.__demo()`.
   - `guardrail`: red flashing toast banner "⛔ 403 BLOCKED — {reason} · {debtor_name} · {message}",
     auto-hides after 6s; also pulses the sandbox badge red while active.
   - `spend`: updates P&L (`running_pnl_usd`) if present; already logged via existing
     `appendEvent` branch (field names `concept`/`amount_usd` matched what was already there).
   - `decision`/`guardrail` also get entries in the event log with a new `.kind.guardrail` CSS class.

5. Header: added static `🛡️ NemoClaw sandbox: active` badge (`#sandbox-badge`), reinforced
   (turns red + pulses) on a `guardrail` event.

6. Fixed hardcoded hostname `settle.<TAILNET_ID>.ts.net` → `<TAILSCALE_FUNNEL_DOMAIN>`
   (only 1 occurrence existed, in the header "live at" tag — confirmed via full-file grep).

7. `window.__demo()` — deterministic async replay, ~1.5s between steps, calls the real
   `handleEvent()` (same path as production SSE): `init → decision (voz→email downgrade) →
   guardrail (opt_out) → spend → earn (P&L jumps 0.90→2.90, cost curve bends 0.31→0.11)`.
   Auto-runs 300ms after `load` if URL has `?demo=1`.

## Assumptions from reading sidecar.py (read-only)

- `init` and `earn` payload shapes taken verbatim from the two `broadcast()`/`yield` sites in
  sidecar.py — no guessing needed there.
- `decision`, `guardrail`, and the new-shape `spend` (with `running_pnl_usd`) are **not yet
  emitted anywhere in the current sidecar.py** — it only inserts `spend` ledger rows in
  `/twilio/status` without broadcasting. Handlers were built strictly to the shapes given in the
  task spec, ready to receive them once sidecar.py is updated to emit them.
- `recurring_monthly_cents()` confirms no per-bill breakdown exists server-side — only a
  SUM(monthly_cents) total — so item labels had to stay static per the fallback instruction.

## Verification

- Extracted the single inline `<script>...</script>` block (the CDN `<script src=...>` tag has
  no inline body and wasn't matched) and ran `node --check` on it: **passed, zero syntax errors**.
- Sidecar process was not running on the server at verification time (port 8444, no listener) —
  outside this file's scope, so live end-to-end SSE wasn't exercised; `?demo=1` was verified by
  static/code inspection only, not a live browser screenshot.
