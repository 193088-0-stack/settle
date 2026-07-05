# Setup — Settle (concreto, para arrancar el build)

> Linux only (las skills de Stripe están gated en Windows). Corre en el server. Node 20+ para herramientas Stripe.

## Stack mínimo
- **Lenguaje:** Python 3.11 (sidecar + skills) · Node 20 (Stripe CLI/herramientas).
- **DB:** SQLite (`settle.db`) — suficiente para la demo.
- **Servicios:** Stripe (live) · Twilio · ElevenLabs · Resend (o SMTP).

## Variables de entorno (`.env` — NUNCA en logs ni en el repo; en NemoClaw las inyecta el broker)
```
STRIPE_SECRET_KEY=sk_live_...
STRIPE_WEBHOOK_SECRET=whsec_...
STRIPE_CONNECT_ACCOUNT=acct_...        # opcional; si no da tiempo, Checkout directo
TWILIO_ACCOUNT_SID=AC...
TWILIO_AUTH_TOKEN=...
TWILIO_FROM=+1...
ELEVENLABS_API_KEY=...
ELEVENLABS_VOICE_ID=...
RESEND_API_KEY=re_...
NVIDIA_API_KEY=nvapi-...               # Nemotron 3 Ultra vía build.nvidia.com / NIM
```

## Esquema DB
```sql
CREATE TABLE debtors(id TEXT PRIMARY KEY, name TEXT, contact TEXT, consent INTEGER, opt_out INTEGER DEFAULT 0);
CREATE TABLE invoices(id TEXT PRIMARY KEY, debtor_id TEXT, amount_cents INT, due_date TEXT, status TEXT); -- status: open|paid
CREATE TABLE ledger(ts TEXT, kind TEXT, concept TEXT, amount_cents INT); -- kind: earn|spend
```

## Stripe — EARN real
- Webhook live: `stripe listen` es para test; para **live** crear endpoint en el dashboard apuntando al sidecar público (usar el dominio/funnel del server con TLS).
- Eventos a escuchar: `payment_intent.succeeded`, `charge.succeeded`.
- Comisión: con Connect → `application_fee_amount` en el PaymentIntent del deudor. Sin Connect (fallback) → Checkout directo a la cuenta del agente = "comisión", earn igual de real.
- Pay link por factura: Payment Link o Checkout Session con `metadata.invoice_id` para conciliar en el webhook.

## Webhook sidecar (FastAPI, esqueleto)
```python
# verifica firma con STRIPE_WEBHOOK_SECRET → on payment_intent.succeeded:
#   invoice_id = event.data.object.metadata['invoice_id']
#   marca invoice paid; ledger += earn(recuperado) + earn(comisión)
#   push SSE al dashboard
```

## Voz (Twilio + ElevenLabs)
- ElevenLabs TTS del script → mp3 → servirlo por URL pública → Twilio `<Play>` en TwiML.
- Script SIEMPRE abre con: *"Hola, soy un asistente de IA de [Acme]. Te llamo por la factura #… ¿es buen momento?"* + opt-out.
- Registrar costo de la llamada y del TTS en `ledger` como `spend`.

## NemoClaw `policy.yaml` (allowlist) — o fallback Docker
```yaml
network:
  allow:
    - host: api.stripe.com      ports: [443]  verbs: [GET, POST]
    - host: api.twilio.com      ports: [443]  verbs: [GET, POST]
    - host: api.elevenlabs.io   ports: [443]  verbs: [GET, POST]
    - host: api.resend.com      ports: [443]  verbs: [POST]
  default: deny        # cualquier otro host → 403
credentials:
  broker: true         # el modelo nunca ve los tokens; el proxy autentica a la salida
observability:
  atif: true           # trazas vía NeMo Relay
```
**Fallback sin NemoClaw:** contenedor Docker con proxy de egress (squid/iptables) que solo deja salir esos 4 hosts; demostrar en cámara un `curl` a otro host → bloqueado. Mostrar el `policy.yaml` como la intención de producción.

## Orden de arranque
1. `.env` + DB sembrada (Acme + 5 facturas + deudores consentidos).
2. Sidecar arriba + webhook live registrado + **cargo de prueba $1** → ver P&L moverse.
3. Dashboard SSE.
4. Skill de voz + take grabado.
5. Skill prioritize + tarjeta DECISIÓN.
6. policy.yaml / sandbox + ATIF + snapshot.
