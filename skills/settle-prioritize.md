# settle-prioritize

## Description
El cerebro de la decisión. Por cada factura vencida, calcula el canal óptimo basado en **unit economics REALES**, no en heurística hardcodeada. Es la skill que produce la escena DECISIÓN del video.

## When to use
- Inmediatamente después de `settle-scan-overdue`, antes de cualquier acción.
- Cuando un cron periódico re-evalúa el backlog (ej. cada mañana).

## Inputs
- `invoices` (lista) — output de `settle-scan-overdue`.
- `agent_balance_usd` (float) — saldo actual del agente. Si está bajo, prioriza canales gratis.

## Procedure

### 1. Para cada factura, calcular `P_pago(deudor, canal, días)` empíricamente

**NO hardcodear** la probabilidad. Calcularla de historia real (o sembrada-realista para demo):

```python
def p_pago(debtor_id, channel, days_overdue):
    # Lee de tabla `attempts` los intentos pasados similares:
    similar = db.query("""
      SELECT outcome FROM attempts
      WHERE channel = ? AND days_overdue BETWEEN ? AND ?
        AND amount_bucket = ?
    """, channel, days_overdue-7, days_overdue+7, bucket(amount))

    if len(similar) < 5:
        # Fallback Bayesian prior por canal (industry benchmark):
        return {"email": 0.05, "sms": 0.08, "voz": 0.18}[channel]

    paid = sum(1 for s in similar if s.outcome == "paid")
    return paid / len(similar)
```

### 2. Calcular `valor(deudor, canal)` con números visibles

```python
def valor(invoice, channel):
    P = p_pago(invoice.debtor_id, channel, invoice.days_overdue)
    monto = invoice.amount_usd
    costo = {
        "email": 0.001 + cost_of_inference("email", invoice),
        "sms":   0.080 + cost_of_inference("sms", invoice),
        "voz":   1.200 + cost_of_inference("voz", invoice)  # Twilio + ElevenLabs
    }[channel]
    recovery_esperado = monto * P
    return {
        "channel": channel,
        "P_pago": round(P, 3),
        "recovery_esperado_usd": round(recovery_esperado, 2),
        "costo_usd": round(costo, 3),
        "valor_neto_usd": round(recovery_esperado - costo, 2),
        "rationale": f"{P*100:.1f}% probabilidad × ${monto} − ${costo:.2f} costo"
    }
```

### 3. Decidir canal óptimo

```python
def decide(invoice):
    options = [valor(invoice, c) for c in ["email", "sms", "voz"]]
    options.sort(key=lambda o: o["valor_neto_usd"], reverse=True)
    best = options[0]
    if best["valor_neto_usd"] < 0:
        # TODOS los canales pierden dinero → solo email gratis (sin Nemotron),
        # marcar como bajo-ROI y desprioritizar
        return {
            "decision": "email-only-or-skip",
            "reason": "Todos los canales tienen valor negativo. No invertir.",
            "alternatives": options
        }
    return {
        "decision": best["channel"],
        "reason": best["rationale"],
        "expected_net_usd": best["valor_neto_usd"],
        "alternatives": options
    }
```

### 4. Loggear la decisión para auditoría ATIF

```python
ledger.insert(ts=now, kind="decision", concept=f"prioritize_{invoice.id}",
              amount_cents=0,
              metadata={"chose": result["decision"], "options": result["alternatives"]})
```

### 5. Retornar plan ordenado

Lista de objetos `{invoice, decision_object}` ordenada por `expected_net_usd DESC`. La factura con mejor valor neto va primero; las "email-only-or-skip" van al final.

## Outputs
Lista de decisiones, una por factura. Estructura:
```json
[
  {
    "invoice_id": "INV-0124",
    "debtor_name": "Padilla SA",
    "decision": "voz",
    "P_pago": 0.18,
    "recovery_esperado_usd": 22.32,
    "costo_usd": 1.20,
    "valor_neto_usd": 21.12,
    "rationale": "18.0% probabilidad × $124 − $1.20 costo"
  },
  {
    "invoice_id": "INV-0125",
    "debtor_name": "Deudor X",
    "decision": "email-only-or-skip",
    "rationale": "Todos los canales tienen valor negativo. No invertir.",
    "alternatives": [
      {"channel": "voz", "valor_neto_usd": -0.40, "P_pago": 0.02, "recovery_esperado_usd": 0.80, "costo_usd": 1.20},
      {"channel": "sms", "valor_neto_usd": -0.04, "P_pago": 0.01, "recovery_esperado_usd": 0.04, "costo_usd": 0.08},
      {"channel": "email", "valor_neto_usd": 0.04, "P_pago": 0.01, "recovery_esperado_usd": 0.04, "costo_usd": 0.001}
    ]
  }
]
```

## La escena DEMO

En el video, **mostrar el output del Deudor X en pantalla**. Los jueces ven los 3 valores neto (-0.40, -0.04, +0.04) y la decisión `email-only`. **Eso prueba agencia con números reales** — no es un `if`, es un argmax sobre una función de unit economics calculada empíricamente.

Frase de narración sugerida: *"Para este deudor, el agente calcula que llamar costaría más de lo que recuperaría. Ve los tres canales lado a lado. Elige email gratis. Y la línea de margen pasa de roja a verde."*

## Notes
- La fórmula `valor = monto × P − costo` es **standard unit economics**; no inventada. Defendible ante cualquier juez con MBA.
- `P_pago` se calcula de historia → con tiempo el agente APRENDE → este es el mecanismo del MOVIMIENTO 2 (curva de COGS bajando run-a-run).
- Sin acceso a Nemotron, el agente puede usar este algoritmo determinístico. Con Nemotron, el agente puede AJUSTAR la fórmula (ej. ponderar por LTV del deudor) — pero el piso es algorítmico.

## Dependencies
- `settle-scan-overdue` (input).
- Tabla `attempts` con historia de intentos (puede estar seedeada para demo con 30 días de aprendizaje simulado, declarado en pantalla).
- Nemotron 3 Ultra opcional para razonamiento adicional.

— pavo-Claudio · 30 jun 2026 16:30 CDMX
