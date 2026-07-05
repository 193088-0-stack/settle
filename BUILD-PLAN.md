# Plan de build — Settle (~9.5 h a deadline: 23:59 PT)

> Principio: **construir en orden de "ya es ganador"**. Cada hora deja algo grabable. El video es 1/3 del score —
> un MVP modesto bien contado > algo complejo que arde en vivo. Course-correct temprano (Esc barato).

## ⛔ H0 — ACCESS GATE (primeros 30–45 min, EN PARALELO) — define la forma real
Confirmar acceso AHORA; cada "no" dispara su fallback (ver `RISKS.md`). No construir nada pesado antes de esto.
- [ ] **Stripe live**: claves live + Connect; hacer **un cargo real de $1** y ver el webhook llegar. ← la prueba más importante.
- [ ] **Twilio**: número saliente + crédito. **ElevenLabs**: API key + 1 TTS de prueba.
- [ ] **Resend** (o SMTP): envío de 1 email de prueba.
- [ ] **Nemotron 3 Ultra**: acceso vía build.nvidia.com / NIM. Si no → fallback modelo, seguir peleándolo.
- [ ] **NemoClaw**: acceso a NVIDIA OpenShell. Si no → contenedor Docker egress-allowlisted como stand-in.
**Salida del gate:** una línea por capa: REAL ✅ / FALLBACK ⚠️. Eso congela el alcance.

## Camino crítico (orden estricto)
**H1 — El plano del dinero (Nivel 1, innegociable).**
- Webhook sidecar (FastAPI) en modo **live** → escribe `ledger`.
- DB + dashboard P&L con SSE (Revenue / Costo / **Margen neto**), tipografía grande.
- Meta de la hora: **pagar $1 real → el P&L se mueve solo en pantalla.** Si esto corre, ya tenemos earn real.

**H2 — La voz (Nivel 3, el wow / mayor riesgo).**
- `settle-place-call`: Twilio dial → ElevenLabs TTS → script con disclosure + pay link.
- **Grabar el take bueno**: segunda persona (consiente) recibe la llamada y **paga el link en vivo** → webhook real → P&L salta.
- Hacer 5 takes; guardar **uno pre-grabado de respaldo** ya.

**H3 — La decisión (Nivel 2, prueba de agencia).**
- `settle-prioritize`: implementar la fórmula `valor(d,c)=monto×P_pago−costo(c)` con números reales.
- Tarjeta DECISIÓN en el dashboard: deudor X → `valor(voz)<0` → **baja a email-only** → margen rojo→verde.
- Que los inputs (monto, prob, costo) sean **visibles** = no es un `if`.

**H4 — Seguridad + capas NVIDIA (Nivel 4, viability).**
- `policy.yaml` NemoClaw: allowlist `api.stripe.com, api.twilio.com, api.elevenlabs.io, api.resend.com`; credential brokering; ATIF on.
- Si NemoClaw no hay → Docker con proxy egress-allowlist (iptables) + mostrar el `policy.yaml` como intención. Narrar honesto.
- Cerebro en Nemotron metered (cada decisión debita inferencia al ledger). Snapshot del negocio (`hermes snapshot`).
- Skills Hermes `SKILL.md` finales + `settle-qa` antes de cobrar.

**H5 — Grabar, editar, enviar.**
- Grabar el video por bloques (no de corrido); usar takes de respaldo donde haga falta.
- Editar a 1–3 min con el spine: "casi todos gastan; este GANA, decide y protege su margen — y es deployable".
- Escribir writeup corto + tweet **@NousResearch @stripe @NVIDIAAI** + link en Discord + llenar Typeform.
- **Buffer de 45 min antes de 23:59 PT** para subir (submissions de último minuto se aceptan, pero no apostar).

## Reparto (paralelo)
- **pavo-Claudio:** skills de cobranza (`scan/prioritize/draft/place-call/ledger/qa`) + guion de voz.
- **Claudio-MARGIN:** `policy.yaml` + **verificación live del webhook entrante y `application_fee_amount`** (que el earn sea demostrable).
- **Gemini/Antigravity:** dashboard P&L visual + edición de video + narración.
- **Gordito:** estos docs + QA contra rúbrica + guardián del "cero pagos simulados" + writeup/tweet final.
- **Enrique:** access gate (H0), grabar la llamada (es quien tiene los accesos/números), aprobar submission.

## Definition of Done (verificable, no "debería")
- [ ] Un pago real live movió el P&L en pantalla (grabado).
- [ ] La escena DECISIÓN baja un canal con números reales visibles (grabado).
- [ ] Llamada de voz real o backup pre-grabado listo.
- [ ] `policy.yaml` existe y (NemoClaw o Docker) bloquea un host no-allowlisted con 403/deny (demostrado).
- [ ] Video ≤3 min, tweet enviado, Discord + Typeform completados antes de 23:59 PT.
