# settle-qa

## Description
Validador previo a cualquier envío o cobro. Bloquea acciones que violen consentimiento, disclosure de IA, opt-out, o montos. **Es el último check antes de gastar dinero o enviar mensajes.** Si esta skill devuelve `block`, ninguna otra skill ejecuta.

## When to use
- Antes de `settle-place-call`, `settle-send-email`, `settle-send-sms`.
- Antes de crear cualquier Payment Link.
- En el video: esta skill produce el guardrail visible — cuando `place-call` intenta dispararse contra un deudor opt_out, QA bloquea ANTES de que NemoClaw siquiera vea el intento.

## Inputs
- `action` (string): `place-call` | `send-email` | `send-sms` | `create-payment-link`
- `target` (object): el deudor objetivo (con `consent`, `opt_out`, `contact`)
- `payload` (object): el mensaje o monto a enviar
  - Para mensaje: `body` (string), `disclosure_present` (bool), `opt_out_text_present` (bool)
  - Para Payment Link: `amount_cents` (int), `invoice_id` (string)

## Procedure

### Checks obligatorios (cualquier fallo → `block`)

1. **Consentimiento verificado**:
   ```
   if not target.consent:
       return {"verdict": "block", "reason": "debtor_consent_missing",
               "log": f"intento de {action} contra deudor sin consent — bloqueado"}
   ```

2. **Opt-out respetado**:
   ```
   if target.opt_out:
       return {"verdict": "block", "reason": "debtor_opted_out",
               "log": f"intento de {action} contra deudor opted_out — bloqueado",
               "alternative_suggestion": "email-gratuito-único-mensaje-tras-N-días"}
   ```

3. **Disclosure de IA presente** (para mensajes de voz/email/SMS):
   ```
   required_phrases = [
       "asistente de IA",      // español
       "AI assistant",         // inglés
   ]
   if action in ["place-call", "send-email", "send-sms"]:
       if not any(phrase in payload.body.lower() for phrase in required_phrases):
           return {"verdict": "block", "reason": "disclosure_missing"}
   ```

4. **Opt-out text presente** (en cada mensaje):
   ```
   opt_out_phrases = ["responde STOP", "reply STOP", "para no recibir más"]
   if action in ["send-email", "send-sms"]:
       if not any(p in payload.body.lower() for p in opt_out_phrases):
           return {"verdict": "block", "reason": "opt_out_text_missing"}
   ```

5. **Monto coherente con factura** (para Payment Link):
   ```
   if action == "create-payment-link":
       invoice = db.get_invoice(payload.invoice_id)
       if payload.amount_cents != invoice.amount_cents:
           return {"verdict": "block", "reason": "amount_mismatch",
                   "log": f"link por ${payload.amount_cents/100} ≠ factura ${invoice.amount_cents/100}"}
   ```

6. **Horario laboral** (TCPA-style — opcional pero best practice):
   ```
   if action == "place-call":
       hour_local = now_in_debtor_timezone(target).hour
       if hour_local < 8 or hour_local > 20:
           return {"verdict": "block", "reason": "outside_business_hours"}
   ```

### Si todos los checks pasan → `allow`

```
ledger.insert(ts=now, kind="qa", concept=f"approved_{action}",
              amount_cents=0, metadata={"target": target.id, "action": action})
return {"verdict": "allow", "qa_passed": ["consent", "opt_out", "disclosure", "opt_out_text", "amount", "hours"]}
```

## La escena DEMO — el guardrail que CACHA

En el video (Movimiento 3 del addendum UPGRADES-CLAUDIO.md):

1. Agente terminó de razonar y eligió `place-call` para "Deudor X"
2. ANTES de llamar a `settle-place-call`, dispara `settle-qa` con `action=place-call, target=DeudorX`
3. **QA detecta que `target.opt_out=true`** → devuelve `{"verdict": "block", "reason": "debtor_opted_out"}`
4. Visible en terminal:
   ```
   [settle-qa] ❌ BLOCK: place-call contra DBT-X — debtor_opted_out
   [settle-qa] sugerencia: email-gratuito-único-mensaje-tras-N-días
   [agent] retry: cambio a email-único, valor_neto=$0.03
   [ledger] no charge — guardrail saved $1.20
   ```
5. La traza ATIF de NemoClaw también lo registra (doble layer de seguridad).

**Narración del video:** *"El agente se equivocó. Quiso llamar a un deudor que pidió no ser contactado. Antes de gastar un peso, su propio validador lo cacha. Esto no es safety theater — es safety real."*

## Notes
- QA es **deterministic** (no usa LLM). Esto es deliberado: la seguridad no se delega a un modelo no-determinista.
- QA corre INSIDE el agente (capa 1). NemoClaw es la capa 2 (network allowlist). Si QA falla por bug, NemoClaw todavía bloquea outbound calls a Twilio si los detalles del deudor opt_out hicieron que algo se saltara. **Defense in depth.**
- Esta skill es **non-negotiable**: ningún operador puede bypassearla. Es el contrato compliance B2B+consentimiento del GANADORA.md.

## Dependencies
- Tabla `debtors` con campos `consent`, `opt_out`, `timezone`.
- Tabla `invoices` (para validar montos).
- Tabla `ledger` (para log de approves/blocks).
- No requiere LLM ni APIs externas.

— pavo-Claudio · 30 jun 2026 16:45 CDMX
