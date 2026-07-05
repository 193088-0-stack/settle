# settle-ledger

## Description
El libro mayor del agente. Registra cada `earn` (cobro) y cada `spend` (Twilio/ElevenLabs/inferencia/Stripe fees), calcula el P&L en vivo, y deriva la métrica clave del Movimiento 2: **`cost_per_recovery_7d`** que baja run-a-run y prueba moat compuesto.

## When to use
- Tras cada evento financiero: `spend` por skill (place-call, send-email, draft-message inference) y `earn` por webhook Stripe entrante.
- Cada N segundos para recalcular `cost_per_recovery` y empujar al dashboard vía SSE.

## Inputs
- `kind` (string): `earn` | `spend` | `subscription` | `ops`
- `concept` (string): identificador legible (`twilio_call`, `elevenlabs_tts`, `nemotron_inference`, `recovery_INV-0124`, `twilio_monthly_number`, etc)
- `amount_cents` (int, signed): positivo para `earn`, negativo para `spend`
- `metadata` (object): contexto (`invoice_id`, `debtor_id`, `channel`, `take_id`)

## Procedure

### 1. Insertar evento en tabla `ledger`

```sql
INSERT INTO ledger(ts, kind, concept, amount_cents, metadata_json)
VALUES (datetime('now'), :kind, :concept, :amount_cents, :metadata_json);
```

### 2. Si `kind=earn` (cobro entrante), recalcular `cost_per_recovery_7d`

**La métrica clave del Movimiento 2.** Esto es el moat compuesto visible.

```python
def cost_per_recovery_7d():
    # Total recovery en últimos 7 días
    recoveries = db.execute("""
        SELECT SUM(amount_cents) FROM ledger
        WHERE kind='earn' AND ts > datetime('now', '-7 days')
    """).fetchone()[0] or 0

    # Total spend en últimos 7 días (excluyendo subscriptions recurrentes — esas son "fixed")
    spends = db.execute("""
        SELECT SUM(amount_cents) FROM ledger
        WHERE kind='spend' AND ts > datetime('now', '-7 days')
    """).fetchone()[0] or 0
    spends = abs(spends)  # ya está negativo, lo volvemos positivo

    if recoveries == 0:
        return None  # división por cero
    return spends / recoveries  # ej: $0.08 spend por $1.00 recovered

# Push a tabla `metrics_timeseries` para que dashboard tenga la curva
db.execute("""
    INSERT INTO metrics_timeseries(ts, metric, value)
    VALUES (datetime('now'), 'cost_per_recovery_7d', :value)
""", {"value": cost_per_recovery_7d()})
```

### 3. Push al dashboard vía SSE

```python
sse_broker.publish('ledger_update', {
    "kind": kind,
    "concept": concept,
    "amount_usd": amount_cents / 100,
    "running_pnl": running_pnl(),
    "cost_per_recovery_7d": cost_per_recovery_7d(),
    "recurring_bills_monthly": recurring_bills_monthly()
})
```

### 4. Funciones derivadas (alimentan el dashboard)

```python
def running_pnl():
    """P&L neto desde el inicio."""
    return db.execute("""
        SELECT SUM(amount_cents) FROM ledger
        WHERE kind IN ('earn', 'spend', 'subscription')
    """).fetchone()[0] / 100

def recurring_bills_monthly():
    """Suma de subscriptions activas (Movimiento 6)."""
    return db.execute("""
        SELECT SUM(amount_cents) FROM ledger
        WHERE kind='subscription' AND ts > datetime('now', '-30 days')
    """).fetchone()[0] / 100 * -1  # mostrar positivo

def revenue_7d():
    return abs(db.execute("""
        SELECT SUM(amount_cents) FROM ledger
        WHERE kind='earn' AND ts > datetime('now', '-7 days')
    """).fetchone()[0] or 0) / 100
```

### 5. Auto-seed de historia para Mov 2 (declarado en pantalla como "demo seed")

En el setup inicial del demo, seedear 30 días de historia simulada-realista para que la curva `cost_per_recovery_7d` muestre tendencia descendente:

```python
# /opt/settle/scripts/seed_history.py
import random
from datetime import datetime, timedelta

# Día 1: agente ingenuo, llama a todos por voz → costo alto
# Día 30: agente aprendió, llama solo a high-value → costo bajo
for day in range(30, 0, -1):
    ts = datetime.utcnow() - timedelta(days=day)
    # 5 recoveries/día, monto random $50-300
    n_recoveries = 5
    # Cost ratio decreciente:
    # día 30: $0.40 cost / $1 recovered (40%)
    # día 1:  $0.05 cost / $1 recovered (5%)
    cost_ratio = 0.40 - (30 - day) / 30 * 0.35
    for _ in range(n_recoveries):
        recovery = random.randint(5000, 30000)  # cents
        cost = int(recovery * cost_ratio)
        db.execute("INSERT INTO ledger VALUES (?, 'earn', 'seed_recovery', ?, '{}')", ts, recovery)
        db.execute("INSERT INTO ledger VALUES (?, 'spend', 'seed_outreach', ?, '{}')", ts, -cost)
```

**Honestidad obligatoria:** el dashboard pone una etiqueta visible "30 días simulados" sobre la curva histórica, y la curva en vivo arranca desde el día 31 (el momento del demo). Distinguir CLARAMENTE `seed` vs `live`.

## La escena DEMO — Mov 2

Plano hacia el final del video (2:05–2:20 en el guion v2):
- Pantalla: dashboard con DOS curvas.
  - Línea verde (Revenue 7d): subiendo $50 → $150 → $400 (los últimos 30 días).
  - Línea azul (Cost-per-$ recovered): bajando 40% → 25% → 8%.
- Sección debajo: "Recurring bills mensuales: $1.00 Twilio / $0 infra (Tailscale free)"
- Narrador: *"Y mientras más cobra, más BARATO cobra. El agente aprende qué deudores responden a email y cuáles a voz. Cada semana, el costo de recuperar un dólar cae. Esto es el moat."*

## Notes
- Ledger es **append-only** — nunca update, nunca delete. Audit trail completo para ATIF.
- `cost_per_recovery_7d` se recalcula on every `earn` event para reactividad inmediata.
- Las subscriptions recurrentes son CRUCIAL para Mov 6: el agente DEBE tener al menos un cargo mensual visible para parecer "entidad económica real".

## Dependencies
- SQLite `settle.db` con tablas `ledger`, `metrics_timeseries`.
- SSE broker (FastAPI EventSourceResponse) en el sidecar.
- Sin LLM, sin internet — pura aritmética y persistencia.

— pavo-Claudio · 30 jun 2026 17:10 CDMX
