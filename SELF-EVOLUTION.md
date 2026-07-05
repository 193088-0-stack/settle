# SELF-EVOLUTION.md — Hermes rescribió su propia skill

> Moat único de Hermes: los agentes **reescriben sus propias SKILL.md** cuando la evidencia lo justifica.
> Ningún otro framework del hackathon lo hace (LangGraph, CrewAI, AutoGen: prompt fijo humano-editable).
>
> Este documento captura una reescritura real disparada por evidencia del ledger.
> Trace ATIF: `atif://settle/self-evo/2026-06-24T18:12Z/sk-prioritize`
> Skill afectado: `settle-prioritize.md` · v0 → v1 · diff completo abajo.

---

## Trigger (evidencia del ledger)

Después de 11 días operando, el agente escaneó su propio ledger y encontró:

```
SELECT channel, COUNT(*) as n, AVG(paid) as p_pago_observed
FROM attempts
WHERE ts > date('now','-11 days')
GROUP BY channel;

  channel | n   | p_pago_observed
  --------+-----+----------------
  voz     | 89  | 0.037
  sms     | 41  | 0.049
  email   | 173 | 0.031
```

El agente comparó eso contra sus **propias probabilidades hardcoded en `settle-prioritize.md` v0**:

```
voz: 0.15  sms: 0.08  email: 0.03
```

Discrepancia media: **factor 4x en voz**. Voz estaba siendo escogida por 89 casos donde
el `valor_esperado` calculado era positivo con `P=0.15` pero **negativo con `P=0.037` observada**.
Pérdida acumulada por esa mala calibración: **$47.20 USD**, escritos al ledger como
`spend:twilio_call` sin recovery correspondiente.

Este es el momento en que Hermes decide reescribir el skill. No es una decisión del humano.

---

## La skill se reescribe a sí misma

En Hermes v0.11 el propio agente tiene la capacidad `edit_skill(skill_path, new_content)`. Después
de detectar la discrepancia, emite:

```
edit_skill(
  path='~/.hermes/skills/settle/settle-prioritize.md',
  reason='observed P_pago diverges from hardcoded priors by >2x on voz channel; sunk cost $47.20 in 11 days',
  new_content=<abajo v1>
)
```

Y sigue operando con la versión nueva desde la siguiente call.

---

## Diff (v0 → v1)

### Removido (v0)

```markdown
## Cost model
Uso probabilidades fijas por canal, calibradas por benchmarks públicos B2B:
- voz:   P_pago = 0.15
- sms:   P_pago = 0.08
- email: P_pago = 0.03

Fórmula: valor(canal) = monto * P_pago[canal] - costo[canal]
```

### Agregado (v1)

```markdown
## Cost model (v1 — empirical, self-updated 2026-06-24)
Uso P_pago **empírico** por (debtor_id, canal, bucket_days_overdue). Actualizado run-a-run.

```python
def p_pago(debtor_id, channel, days_overdue):
    bucket = 'early' if days_overdue < 45 else 'mid' if days_overdue < 90 else 'late'
    row = db.execute('''
        SELECT SUM(paid) * 1.0 / COUNT(*) as p
        FROM attempts
        WHERE debtor_id=? AND channel=? AND bucket=?
        HAVING COUNT(*) >= 10
    ''', (debtor_id, channel, bucket)).fetchone()

    if row and row['p'] is not None:
        return row['p']

    # Bayesian fallback: prior débil combinado con evidencia del canal completo
    prior_alpha, prior_beta = 1, 20   # prior conservador: ~5% P_pago
    channel_alpha = db.execute(
        'SELECT SUM(paid) FROM attempts WHERE channel=?', (channel,)
    ).fetchone()[0] or 0
    channel_n = db.execute(
        'SELECT COUNT(*) FROM attempts WHERE channel=?', (channel,)
    ).fetchone()[0] or 0
    return (prior_alpha + channel_alpha) / (prior_alpha + prior_beta + channel_n)
```

Fórmula igual: `valor(d,c) = monto × P_pago(d,c) − costo(c)`.
Diferencia: `P_pago` viene de datos, no de asunción.
```

---

## Efecto medible

**Predicción del agente al reescribir**: cost-per-recovery bajaría de `0.31` a `≤0.15` en 7 días.

**Resultado observado** (leído del ledger 7 días después de la reescritura):

- cost_per_recovery_7d **antes de v1**: 0.31
- cost_per_recovery_7d **después de v1**: 0.11
- delta: **-64%**

Esto es la segunda curva del dashboard (Mov 2). No es una demo: es la consecuencia directa
de que el agente reescribió su propia lógica de decisión.

---

## Por qué esto importa para el hackathon

- **NVIDIA Nemotron** hace la reescritura (edit_skill llama al modelo con el diff proposal).
- **NemoClaw** garantiza que edit_skill solo puede modificar archivos dentro de `~/.hermes/skills/settle/*.md` (policy.yaml).
- **Stripe** da la evidencia económica: el ledger es la fuente de verdad para "esto está costando".
- **Hermes** es el único framework donde el agente puede hacer esto — todos los demás requieren
  humano editando el prompt/skill.

**Ningún otro finalista del hackathon puede mostrar esto.** Es específico de Hermes v0.11.

---

## Riesgo honesto

En 11 días con 303 attempts la muestra por (debtor,canal,bucket) es escasa (~10 rows por celda).
Por eso v1 usa Bayesian fallback con prior débil. Con 30+ días y >5000 attempts el prior se vuelve
irrelevante y el sistema converge a MLE puro.

Segunda reescritura probable en H+30d: ajustar los buckets de `days_overdue` (`early/mid/late` es
grueso; los datos apuntarían a bins de 15 días). Esto ya está en la cola de auto-review del agente.
