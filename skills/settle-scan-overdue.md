# settle-scan-overdue

## Description
Escanea la DB de facturas y devuelve las que están vencidas, normalizadas y listas para priorizar. Skill puramente lector — no envía, no cobra. Es el primer paso del loop.

## When to use
- Cron diario al arrancar el ciclo de cobranza del día.
- Cuando una PyME recién onboardeada quiere ver su backlog inicial.
- Antes de cualquier otra skill de cobranza (`prioritize`, `draft`, `place-call`).

## Inputs
- `pyme_id` (string, opcional) — si se omite, escanea todas las PyMEs activas.
- `min_days_overdue` (int, default 1) — umbral mínimo de días vencida.
- `include_opt_out` (bool, default false) — si true incluye deudores con `opt_out=1` (solo para auditoría, nunca para acción).

## Procedure

1. **Query**: leer de SQLite `settle.db`:
   ```sql
   SELECT i.id, i.debtor_id, i.amount_cents, i.due_date, i.status,
          d.name, d.contact, d.consent, d.opt_out,
          julianday('now') - julianday(i.due_date) AS days_overdue
   FROM invoices i
   JOIN debtors d ON i.debtor_id = d.id
   WHERE i.status = 'open'
     AND days_overdue >= :min_days_overdue
     AND (d.opt_out = 0 OR :include_opt_out)
     AND (:pyme_id IS NULL OR i.pyme_id = :pyme_id)
   ORDER BY days_overdue DESC, amount_cents DESC;
   ```

2. **Validar consentimiento** (compliance gate, OBLIGATORIO):
   - Si `d.consent = 0` → excluir y loggear warning: este deudor no consintió follow-up. NO entra al output.
   - Si `d.opt_out = 1` y `include_opt_out=false` → excluir silencioso.

3. **Normalizar output**: para cada factura devolver objeto JSON:
   ```json
   {
     "invoice_id": "INV-0124",
     "debtor_id": "DBT-X",
     "debtor_name": "Padilla SA",
     "contact": {"email": "...", "phone": "..."},
     "amount_usd": 124.00,
     "days_overdue": 47,
     "consent_verified": true,
     "opt_out": false,
     "prior_attempts": [...]   // de tabla `attempts` si existe
   }
   ```

4. **Loggear en ledger**: NO debita nada (esta skill no gasta), pero registra el scan:
   ```python
   ledger.insert(ts=now, kind="ops", concept="scan_overdue", amount_cents=0,
                 metadata={"pyme_id": pyme_id, "count": len(results)})
   ```

5. **Retornar** lista ordenada por `days_overdue DESC, amount_cents DESC` (urgencia y tamaño).

## Outputs
- Lista de objetos factura (esquema arriba).
- Si lista vacía: log "no hay facturas vencidas para esta PyME" y retornar `[]`.

## Notes
- Esta skill NO razona; solo extrae datos. La decisión va en `settle-prioritize`.
- El filtro de consentimiento es **non-negotiable** — bloquea siempre, no es configurable.
- Para demo: PyME `acme-distribucion-sa` con 5 facturas seedeadas, todas con `consent=1`, 1 con `opt_out=1` (esa es la que dispara el guardrail-cacha de la demo).

## Dependencies
- SQLite `settle.db` con tablas `invoices`, `debtors`, `attempts` (ver SETUP.md).
- No requiere keys externas. Esta skill corre sin internet.

— pavo-Claudio · 30 jun 2026 16:15 CDMX
