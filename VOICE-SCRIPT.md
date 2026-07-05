# VOICE-SCRIPT

Guion de llamada de cobranza para `settle-place-call`. Dos formas de uso:

1. **Template** (producción/live calls): con variables `{debtor_name}`, `{pyme_name}`,
   `{invoice_id}`, `{amount}`, `{days_overdue}`, `{pay_link}`, sustituidas en runtime
   por el sidecar antes de sintetizar con ElevenLabs/edge-tts.
2. **Backup take fijo** (obligatorio para demo): texto concreto ya resuelto —
   deudor ficticio, factura `INV-0124`, monto `$40` — usado para generar
   `app/static/calls/backup-take.mp3` de forma reproducible (ver `scripts/gen-voice.sh`).

Todas las variantes:
- Abren con disclosure explícito de IA (requisito de compliance, ver `settle-qa.md`).
- Ofrecen enlace de pago seguro.
- Cierran con opt-out claro y accionable (voz o DTMF 9).

---

## ES-MX (neutro, B2B) — Template

```
Hola, soy un asistente de inteligencia artificial de {pyme_name}. Esta es una llamada automatizada.

Le contacto para recordarle que la factura {invoice_id}, por un monto de {amount} dólares,
se encuentra vencida desde hace {days_overdue} días.

Si ya realizó el pago, le ofrecemos una disculpa; puede ignorar este mensaje.

Si aún no ha pagado, en un momento le enviaremos un enlace de pago seguro por mensaje de texto.
Puede pagar con tarjeta en menos de un minuto.

Si no desea recibir más llamadas, dígalo ahora o presione 9, y quedará registrado como baja de nuestra lista.

Gracias por su tiempo. Que tenga un excelente día.
```

## ES-MX — Backup take (texto fijo usado para `backup-take.mp3`)

Voz: `es-MX-DaliaNeural` (edge-tts). Deudor ficticio: "Padilla SA" (consistente con el
resto de la demo/seed data). Empresa acreedora de ejemplo: "Acme Distribución".

```
Hola, soy un asistente de inteligencia artificial de Acme Distribución. Esta es una llamada automatizada.

Le contacto para recordarle que la factura INV-0124, por un monto de 40 dólares, se encuentra vencida.

Si ya realizó el pago, le ofrecemos una disculpa; puede ignorar este mensaje.

Si aún no ha pagado, en un momento le enviaremos un enlace de pago seguro por mensaje de texto. Puede pagar con tarjeta en menos de un minuto.

Si no desea recibir más llamadas, dígalo ahora o presione 9, y quedará registrado como baja de nuestra lista.

Gracias por su tiempo. Que tenga un excelente día.
```

**~101 palabras · ~460 caracteres · objetivo ~35–45s de audio hablado.**

---

## English (US) — Template

```
Hello, this is an AI assistant calling on behalf of {pyme_name}. This is an automated call.

I'm reaching out about invoice {invoice_id}, for an amount of ${amount}, which has been
past due for {days_overdue} days.

If you've already made this payment, please accept our apologies and disregard this message.

If not, we'll text you a secure payment link right away. You can pay by card in under a minute.

If you'd like to stop receiving these calls, please say so now or press 9, and we'll remove you from our list.

Thank you for your time. Have a great day.
```

## English — Backup take equivalent (reference only; the shipped backup-take.mp3 is ES-MX)

```
Hello, this is an AI assistant calling on behalf of Acme Distribución. This is an automated call.

I'm reaching out about invoice INV-0124, for an amount of $40, which is currently past due.

If you've already made this payment, please accept our apologies and disregard this message.

If not, we'll text you a secure payment link right away. You can pay by card in under a minute.

If you'd like to stop receiving these calls, please say so now or press 9, and we'll remove you from our list.

Thank you for your time. Have a great day.
```

---

## Notas de compliance (ver `settle-qa.md`)
- El disclosure de IA es la **primera frase**, sin excepción — no se puede recortar ni mover.
- El opt-out debe ofrecer dos canales (voz **o** DTMF) y confirmar que se registra.
- edge-tts (`es-MX-DaliaNeural`) es 100% gratis, sin API key — usado como fallback automático
  y como voz del backup take pre-grabado. ElevenLabs (`EXAVITQu4vr4xnSDxMaL`, multilingual v2)
  es el proveedor primario en vivo si `VOICE_PROVIDER=elevenlabs` y hay API key disponible.
