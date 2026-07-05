# Arquitectura — Settle

## Componentes
1. **Agent core (Hermes)** — corre el loop, carga skills, vive en el sandbox. Modelo: Nemotron 3 Ultra.
2. **Skills (`SKILL.md`)** — capacidades cargadas on-demand:
   - `settle-scan-overdue` — lee el ledger AR (DB), devuelve facturas vencidas (monto, días, contacto, flag de consentimiento).
   - `settle-prioritize` — **el cerebro de la decisión.** Por factura calcula `recovery_esperado = monto × P(pago | canal, días)` vs `costo(canal)`; elige canal o **skip**. Output: plan de acción ordenado. *Esta es la escena DECISIÓN.*
   - `settle-draft-message` — redacta email/SMS/voz con **disclosure de IA + opt-out**.
   - `settle-place-call` — Twilio + ElevenLabs: llama, reproduce script, ofrece pay link.
   - `settle-send` — email (Resend) / SMS (Twilio).
   - `settle-ledger` — registra cada **gasto** (Twilio/ElevenLabs/inferencia) y cada **earn** (webhook); expone el P&L.
   - `settle-qa` — valida el mensaje (consentimiento presente, disclosure presente, monto correcto) **antes** de enviar/cobrar.
3. **Webhook sidecar** — servicio FastAPI escuchando eventos Stripe **live** (`payment_intent.succeeded`/`charge.succeeded`); escribe al ledger DB y empuja al dashboard por SSE.
4. **Dashboard P&L** — página web simple que lee el ledger y se actualiza en vivo. **El plano que gana el video.**
5. **DB** — SQLite/Postgres: `invoices`, `debtors(consent,opt_out)`, `ledger(ts,tipo,concepto,monto)`.
6. **Sandbox (NemoClaw)** — `policy.yaml` allowlist + credential brokering + ATIF (NeMo Relay).

## Data flow (un ciclo)
1. PyME demo *Acme Distribución SA* sembrada: 5 facturas vencidas, deudores que **consienten**.
2. `scan-overdue` → 5 vencidas.
3. `prioritize` (Nemotron) → deudor **A**: voz (recovery alto). Deudor **X**: recovery < costo de voz → **email-only** (escena DECISIÓN). Resto ranqueado.
4. `qa` ok → `place-call`(A) → ElevenLabs voz → A paga link → **webhook real** → `ledger`: +recuperado, +comisión → margen sube.
5. El gasto (voz+inferencia) ya debitó en rojo → **margen neto visible**.
6. Footer "Powered by Settle" en el email a los demás → adquisición.

## Real vs. comprimido (sin trampa)
**REAL (el jurado lo checaría):**
- Stripe **live mode**, factura real chica ($2–5), pago real, **webhook entrante real**, ledger movido por eventos reales.
- **Una llamada de voz real** (Twilio+ElevenLabs) a una **segunda persona que consiente** y que **paga de verdad**.
- Inferencia Nemotron metered (si hay acceso); `policy.yaml` + ATIF visibles; skills Hermes reales.

**COMPRIMIDO (honesto, declarable):**
- La "PyME" y los "deudores" son **datos demo que tú posees y consientes** (no terceros).
- Solo **1** de las 5 facturas se paga con dinero real en cámara; las demás ilustran el ranking.
- **Backup de la llamada pre-grabado** (5 takes).
- ❌ **Nada de pagos simulados / modo test en el video.** El dólar que aterriza es real.

## 🎯 Corte de "demo mínima ganadora" (si el tiempo colapsa)
Construir en este orden; cada nivel ya es competitivo:
- **Nivel 1 (innegociable):** pago real live → webhook → **P&L latiendo**. Esto solo ya supera a la masa (earn real).
- **Nivel 2:** escena **DECISIÓN** (fórmula de unit-economics en pantalla bajando un canal). Prueba agencia + pérdida real.
- **Nivel 3:** **llamada de voz real** (el wow) — o su backup pre-grabado.
- **Nivel 4:** sandbox NemoClaw + ATIF + Nemotron metered (la capa de seguridad/viability).
Si Nivel 4 falla por acceso → fallbacks en `RISKS.md`, narrados con honestidad. Niveles 1–3 no dependen de NVIDIA.

## La fórmula de la decisión (mostrarla en cámara, que no sea un `if`)
```
Para cada deudor d, canal c ∈ {email, sms, voz}:
   valor(d,c) = monto(d) × P_pago(d, c, días_vencido) − costo(c)
elige c* = argmax valor(d,c);  si max valor < 0 → SKIP / solo email gratis
costo(voz) ≈ $1.20 · costo(sms) ≈ $0.08 · costo(email) ≈ $0.001 (+ inferencia metered)
```
En el video se ven los números reales para el deudor X → `valor(voz) < 0` → baja a email → margen rojo→verde.
