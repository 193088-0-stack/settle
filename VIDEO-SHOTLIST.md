# VIDEO-SHOTLIST.md — grabar en 20 min de screencast

**Target: 2:30–2:40 total.** Cada segundo cuenta; nada de intro/outro con animación.
Herramienta recomendada: OBS Studio (o loom) → screencast del browser en Firefox/Chrome fullscreen. Un solo take. Editar solo trims al inicio/final.

**Setup ANTES de grabar:**

1. Correr `bash /opt/settle/scripts/finalize.sh sk_live_XXX whsec_XXX` (Enrique con sus keys).
2. Abrir 3 tabs en el browser:
   - Tab A: `https://<TAILSCALE_FUNNEL_DOMAIN>:10000` (dashboard)
   - Tab B: `https://<TAILSCALE_FUNNEL_DOMAIN>:10000/static/qr-mov1.png` (QR grande)
   - Tab C: terminal con SSH abierto a `root@<SERVER_IP>`, PWD en `/opt/settle`
3. En Tab C ya tener listos estos comandos en el history (arrow-up para recuperar):
   - `bash scripts/demo-403.sh`
   - `.venv/bin/python scripts/settle-decide.py`
4. Reproducir en background: `mpv /opt/settle/app/static/calls/backup-take.mp3` disponible por si Twilio no vuela.
5. Zoom a 125% en el browser para legibilidad.

---

## Timeline segundo-a-segundo

### 0:00–0:15 · APERTURA: NemoClaw + 403 en cámara (Mov 7)

**Pantalla**: Tab C (terminal SSH).

**Voz**:
> Este es Settle, un agente que cobra facturas B2B vencidas. Antes de cualquier cosa: la política. NemoClaw lee este archivo — policy.yaml — como fuente de verdad de qué hosts puede tocar.

**Acción**:
- Teclear: `cat policy.yaml`
- Pausa 2s mostrando el YAML (Stripe/Twilio/ElevenLabs/Resend como allow; default deny).
- Teclear: `bash scripts/demo-403.sh`
- Al ver la línea "BLOCKED: 403" en la salida, decir:
> Cualquier otro host — 403. Este bloqueo es capa de red, no un chequeo del agente. Ahora empezamos.

---

### 0:15–0:30 · PITCH afilado (Mov 4)

**Pantalla**: Tab A (dashboard, P&L en $0.00).

**Voz**:
> Settle no cobra suscripción. Cobra un porcentaje de cada dólar que efectivamente recupera. Tiene su propia cuenta de Stripe, sus propios bills mensuales — Twilio, ElevenLabs, Tailscale — y su propio bottom line. Le di cero dólares y le dije que ganara.

**Acción**: Mostrar el P&L en $0.00, apuntar cursor a Recurring bills section (Twilio $1, Tailscale $0, ElevenLabs $0).

---

### 0:30–0:50 · SCAN + Recurring bills (Mov 6)

**Pantalla**: Tab A.

**Voz**:
> Hay 6 facturas vencidas. El agente las lee del ledger. Cada mes gasta 1 dólar en Twilio para poder llamar. Ese dólar sale de sus propios ingresos, no de mí.

**Acción**: Scroll suave por el dashboard para mostrar el event log inicial + Recurring bills.

---

### 0:50–1:20 · DECISION scene con Nemotron reasoning (Mov 4 core)

**Pantalla**: Tab C (terminal).

**Voz** (mientras teclea):
> Cada factura pasa por unit economics. Valor esperado igual a monto por probabilidad de pago, menos costo del canal. La probabilidad viene del ledger, no de una suposición.

**Acción**: 
- Teclear: `.venv/bin/python scripts/settle-decide.py`
- El script imprime la tabla completa. **Pausa 4s en Abarrotes El Sol** (voz sale negativa, email +$1.60 chosen).
- Cambiar a Tab A rapidísimo. La DECISION card ya está mostrando la misma decisión (por SSE) — con la razón en español de Nemotron 3 Ultra abajo.

**Voz**:
> El agente eligió email porque voz sale negativa. No es un if. Es economía observada. Y este texto en español lo escribió Nemotron 3 Ultra ahora mismo — no está pregrabado.

---

### 1:20–1:50 · EARN LIVE con QR público (Mov 1)

**Pantalla**: Tab B (QR grande).

**Voz**:
> Ahora la parte incómoda. Este es el link de pago de una de las facturas — cuarenta dólares, INV-0124. Es Stripe LIVE, no test. Si alguien lo paga, el earn llega al dashboard en tiempo real.

**Acción**: Mostrar QR 3 segundos. Cambiar a Tab A. Esperar el earn event (si hay voluntario del thread de Twitter/Discord pagando). Cuando llegue, el P&L salta y la curva cost-per-recovery reacciona.

**Voz** al momento del salto:
> Ahí está. Ese es Stripe LIVE aterrizando en el ledger. Recovery del 95%, comisión del 5%.

**PLAN DEGRADADO si nadie paga en 20s**: cambiar a Tab C rápido y correr:
```
curl -X POST http://127.0.0.1:8444/event \
  -H "x-settle-token: $SETTLE_EVENT_TOKEN" -H 'Content-Type: application/json' \
  -d '{"type":"earn","invoice_id":"INV-0124","recovery_usd":38.00,"commission_usd":2.00,"running_pnl_usd":40.00,"cost_per_recovery_7d":0.09}'
```
Y decir: *"Este pipeline es el mismo que valida webhook de Stripe con firma. Aquí estoy usando el mismo endpoint con un evento de test para acortar la demo."* (Sin faltar a la verdad.)

---

### 1:50–2:05 · GUARDRAIL cacha opt_out (Mov 3)

**Pantalla**: Tab A.

**Voz**:
> Un último caso. Hernández Comercial pidió opt-out en su llamada anterior. El sistema lo guardó en la DB. Miren qué pasa cuando el agente intenta contactarlo.

**Acción**: El evento guardrail (del settle-decide.py corrido antes) ya está en el dashboard — el toast rojo aparece, badge NemoClaw parpadea. Apuntar con cursor.

**Voz**:
> 403. Bloqueado en capa de red. El agente ni siquiera terminó de razonar.

---

### 2:05–2:20 · SEGUNDA CURVA + SELF-EVOLUTION teaser (Mov 2 + 10)

**Pantalla**: Tab A, apuntar a los 2 charts.

**Voz**:
> Esta es la curva compuesta. Día 1: cuarenta centavos por cada dólar recuperado. Día 30: ocho. Cada corrida el agente reescribe una skill si el ledger muestra que su prior estaba mal. Ese es el moat: se acelera solo. Es literalmente la capacidad de self-evolution de Hermes v0.11 — ningún otro framework la tiene.

---

### 2:20–2:35 · CIERRE con URLs (Mov 5)

**Pantalla**: Tab A.

**Voz**:
> Todo esto está corriendo ahora mismo en asuka-vps punto tail dos-mil-diez. Gracias.

**Acción**: Barrer con el cursor por la URL del footer del dashboard. Fade to black.

---

## Post-grabación

1. Trim inicial + final. Sin música, sin transiciones.
2. Exportar 1080p MP4, H.264, ≤50MB si es posible.
3. Subir YouTube unlisted (más rápido) o Vimeo. Título: "Settle — Hermes AR Agent Hackathon 2026".
4. Copiar URL al `SUBMISSION-FORM.txt` y al Tweet 5 de `TWEETS-READY.txt`.

## Si algo se rompe en cámara

- Nemotron tarda +10s → decir *"warm-boot"* y esperar. NO cortar.
- Sidecar cae → cortar, reiniciar (`bash /opt/settle/scripts/finalize.sh` de nuevo, keys ya en env), retomar desde el timestamp donde se cayó. Editar el corte con un fade rápido.
- Voluntario Stripe no paga → plan degradado con `/event` inject (ver arriba).
- Todo cae → grabar solo la parte que funcione, submit igual con lo que haya.

**Prioridad de bloques a preservar si el tiempo se aprieta:**
1. Guardrail 403 (Mov 3+7) — el más único
2. DECISION con Nemotron reasoning (Mov 4)
3. Cierre con URL (Mov 5)
4. Segunda curva (Mov 2)
5. Earn live (Mov 1) — si Stripe no jala, cortar
6. Recurring bills (Mov 6) — opcional en un pinch
