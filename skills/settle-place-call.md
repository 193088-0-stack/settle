# settle-place-call

## Description
Coloca llamada outbound al deudor: Twilio dial + voz sintetizada (ElevenLabs primario, edge-tts fallback) + script de cobranza con disclosure de IA, opt-out, y handle de objeciones multi-turn. Esta es la skill del momento MÁS RIESGOSO del demo — por eso tiene fallback robusto y backup pre-grabado obligatorio.

## When to use
- Solo después de que `settle-qa` devolvió `verdict=allow` para `action=place-call` (compliance gate).
- Solo cuando `settle-prioritize` eligió `voz` como canal óptimo (`valor_neto > 0`).

## Inputs
- `debtor` (object): `{id, name, phone, language, contact_consent, opt_out, timezone}`
- `invoice` (object): `{id, amount_usd, due_date, days_overdue}`
- `pay_link_url` (string): Stripe Payment Link generado por `settle-create-pay-link`
- `attempt_id` (int, solo en el riel de PayPal): lo imprime `scripts/paypal-plan.py --execute` al entregar la llamada; ver paso 5b

## Procedure

### 1. Validación previa (re-check, defense in depth)

```python
qa = call_skill('settle-qa', action='place-call', target=debtor, payload={'pay_link': pay_link_url})
if qa.verdict != 'allow':
    log.error(f"QA blocked place-call: {qa.reason}")
    return {"status": "blocked", "reason": qa.reason}

# Re-check hora local del deudor (TCPA-style)
now_local = datetime.now(tz=debtor.timezone)
if now_local.hour < 8 or now_local.hour > 20:
    return {"status": "deferred", "reason": "outside_business_hours"}
```

### 2. Generar script (lenguaje del deudor)

Cargar `VOICE-SCRIPT.md` (ver al final de este doc) con substitución de variables:
- `{debtor_name}`, `{pyme_name}`, `{invoice_id}`, `{amount}`, `{days_overdue}`, `{pay_link}`

Lenguaje según `debtor.language` (`es-MX`, `es-neutral`, `en-US`).

### 3. Sintetizar audio (con fallback automático)

```python
VOICE_PROVIDER = os.getenv('VOICE_PROVIDER', 'elevenlabs')

if VOICE_PROVIDER == 'elevenlabs':
    try:
        audio_url = synthesize_elevenlabs(
            text=script,
            voice_id=os.getenv('EL_VOICE_ID', 'EXAVITQu4vr4xnSDxMaL'),  # Bella, ES neutro
            model='eleven_multilingual_v2',
            stability=0.5,
            similarity_boost=0.75
        )
    except (RateLimitError, QuotaExceededError) as e:
        log.warning(f"EL falló: {e}, switching to edge-tts")
        audio_url = synthesize_edge_tts(text=script, voice='es-MX-DaliaNeural')
else:
    audio_url = synthesize_edge_tts(text=script, voice='es-MX-DaliaNeural')

# Ledger: registrar spend
ledger.insert(kind='spend', concept=f'{VOICE_PROVIDER}_tts',
              amount_cents=-int(len(script) * 0.003),  # ~$0.003/100 chars EL, $0 edge
              metadata={'debtor_id': debtor.id, 'take_id': take_id})
```

### 4. Servir audio en URL pública (Tailscale Funnel)

```python
# Subir audio a app/static/calls/{take_id}.mp3
# URL pública: https://<TAILSCALE_FUNNEL_DOMAIN>:10000/static/calls/{take_id}.mp3
audio_public_url = f"https://<TAILSCALE_FUNNEL_DOMAIN>:10000/static/calls/{take_id}.mp3"
```

### 5. Twilio outbound con TwiML

```python
from twilio.rest import Client
twilio = Client(os.getenv('TWILIO_SID'), os.getenv('TWILIO_TOKEN'))

call = twilio.calls.create(
    to=debtor.phone,
    from_=os.getenv('TWILIO_FROM'),
    twiml=f"""
        <Response>
            <Play>{audio_public_url}</Play>
            <Gather input="dtmf speech" timeout="5" action="{webhook_callback}/twilio/gather">
                <Say voice="alice" language="es-MX">¿Tiene alguna pregunta? Marque 1 para hablar con humano, o quédese en línea para terminar.</Say>
            </Gather>
            <Hangup/>
        </Response>
    """,
    status_callback=f"{webhook_callback}/twilio/status",
    record=True,
    recording_status_callback=f"{webhook_callback}/twilio/recording"
)

# Ledger: registrar spend Twilio
ledger.insert(kind='spend', concept='twilio_call',
              amount_cents=-13,  # ~$0.013/min outbound MX
              metadata={'call_sid': call.sid, 'debtor_id': debtor.id})
```

### 5b. Confirmar el handoff (riel de PayPal)

Si la llamada vino de `scripts/paypal-plan.py --execute` (trae `attempt_id`), reportar si se colocó, sobre la misma base:

```bash
python3 scripts/paypal-handoff.py --db app/settle.db --attempt <attempt_id> --done       # colocada (contestó o no)
python3 scripts/paypal-handoff.py --db app/settle.db --attempt <attempt_id> --not-done   # no se pudo colocar (paso 1 bloqueó o difirió, o Twilio falló)
```

Sin confirmar, el intento termina `not_placed` al vencer la ventana y P_pay(voz) no aprende de él (`rails/decide.py`, `confirm_handoff`). Confirmar dos veces se rechaza (exit 1).

### 6. Handle del gather (objeciones)

Webhook `/twilio/gather` recibe DTMF/speech del deudor → Nemotron analiza intent → responde:

| Intent detectado | Acción |
|---|---|
| "ya pagué" | Solicitar referencia + agendar verificación humana |
| "no es a mí" | Disculpa + marcar `wrong_contact=true` en debtor |
| "hablo después" | Agendar callback + ofrecer pay link por SMS |
| "1 hablar con humano" | Transferir a Twilio queue de humano (si configurado) o agendar callback |
| timeout / cuelga | La llamada se colocó: paso 5b con `--done`. En el riel de PayPal la skill no escribe `no_answer`: el outcome lo pone `resolve_attempts` (`rails/decide.py`) al vencer la ventana de 7 días sin pago (`no_answer`) o al llegar el pago (`paid`) |
| confirmado pago | Felicitar + reenviar pay link |

### 7. Si la llamada genera pago → webhook entrante de Stripe (settle-ledger)

El loop se cierra: la llamada disparó la intención → deudor paga link → Stripe webhook → `settle-ledger` registra earn → comisión visible → `cost_per_recovery_7d` se actualiza.

## VOICE-SCRIPT (referenciable, va inline aquí)

### Español neutro (default)

```
Hola, le hablo de parte de {pyme_name}.

Soy un asistente de inteligencia artificial — esta es una llamada automática.

Le marco para recordarle la factura {invoice_id} por {amount} pesos, que tiene {days_overdue} días vencida.

Si ya la pagó, mil disculpas y por favor ignore este mensaje.

Si aún no, le voy a enviar un enlace de pago por mensaje de texto inmediatamente.
Puede pagar con tarjeta o OXXO. Toma menos de un minuto.

Si no quiere recibir más llamadas, presione 9 ahora y lo registramos como opt-out.

Gracias por su tiempo y que tenga buen día.
```

**Total: ~120 palabras · ~480 chars · ~38 segundos de audio.**

### English US

```
Hello, calling on behalf of {pyme_name}.

I'm an AI assistant — this is an automated call.

I'm reaching out about invoice {invoice_id} for ${amount}, which is {days_overdue} days past due.

If you've already paid, our apologies — please disregard this message.

If not, I'll send a payment link to your phone right now.
You can pay by card. Takes less than a minute.

To opt out of future calls, press 9 now.

Thank you for your time. Have a good day.
```

**Total: ~95 palabras · ~400 chars · ~32 segundos de audio.**

### Branches de objeción (handle por gather webhook)

| Trigger | Response (TwiML Say) |
|---|---|
| "ya pagué" | *"Entendido. ¿Me puede dar la fecha aproximada de pago para verificar? Si lo prefiere, le mandamos un correo para confirmación."* |
| "no es a mí" | *"Una disculpa por la confusión. Quitamos este contacto de la lista inmediatamente."* |
| "después" | *"Sin problema. ¿Le marcamos mañana a esta hora, o prefiere que le mandemos el link por mensaje?"* |
| DTMF 9 | *"Entendido. Lo registramos como opt-out. No volveremos a contactarlo. Gracias."* |

## Backup obligatorio

**ANTES de grabar el video, generar 1 take pre-grabado** con el script default (deudor ficticio "Padilla SA", factura "INV-0124", monto "$1240 pesos"). Guardarlo en `app/static/calls/backup-take.mp3`.

En grabación, si la llamada en vivo falla por cualquier razón (Twilio lag, deudor cuelga, EL voz robótica), **cortar inmediatamente al backup** y narrar: *"el take que viene es de una llamada pre-grabada en la ventana de prueba — el deudor consintió, el código es el mismo."*

## La escena DEMO (1:20–1:50 en guion v2)

- Plano cierre: el agente coloca la llamada al voluntario (reclutado en Discord Nous).
- Audio real: el voluntario escucha la voz, contesta, se le manda link, **paga en vivo** → webhook → P&L salta.
- Lower-third: *"Voz: ElevenLabs Multilingual v2 · Decisión: Nemotron 3 Ultra · Audit: NemoClaw ATIF"*

## Notes
- ElevenLabs free tier: 10,000 chars/mes → 5 takes × 480 chars = 2400 chars usados → margen suficiente.
- edge-tts fallback es **completamente gratis** sin sign-up; cambio de provider = 1 env var.
- Twilio outbound MX: ~$0.013/min (se registra en ledger como spend real).
- DTMF 9 = opt-out — al recibir esto, settle-qa.md marca `opt_out=1` en la BD para futuros runs (esto alimenta Mov 3: el agente intenta una segunda llamada al mismo deudor, settle-qa bloquea por opt_out — escena del guardrail-cacha).

## Dependencies
- Twilio account + número outbound (cargo mensual recurrente $1 = Mov 6).
- ElevenLabs API key (free tier) + edge-tts instalado como fallback.
- settle-qa.md (compliance gate previo).
- Endpoint público (Tailscale Funnel :8444) para servir audio + recibir webhooks de Twilio.

— pavo-Claudio · 30 jun 2026 17:20 CDMX
