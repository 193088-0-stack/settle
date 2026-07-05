# settle-send-email

## Description
Envía email transaccional al deudor vía Resend. Última skill de "execute" para el canal email — todas las validaciones (QA + draft) deben haber pasado antes.

## When to use
- Después de `settle-draft-message` (canal=email) con verdict ready.
- Después de `settle-qa` con verdict=allow para action=send-email.
- Cuando `settle-prioritize` decidió email como canal óptimo (o cuando voz/SMS no son viables y email es el fallback gratis del Mov 3).

## Inputs
- `debtor` (object): debe tener `contact_email` válido
- `subject` (string)
- `body` (string): debe incluir disclosure de IA + opt-out (validado por settle-qa)
- `pay_link_url` (string): se inserta en el body
- `invoice_id` (string): para tracking

## Procedure

### 1. Re-validación previa (defense in depth)

```python
qa = call_skill('settle-qa', action='send-email', target=debtor,
                payload={'body': body, 'subject': subject})
if qa.verdict != 'allow':
    log.error(f"QA blocked send-email: {qa.reason}")
    return {"status": "blocked", "reason": qa.reason}
```

### 2. Envío vía Resend API

```python
import requests
import os

RESEND_API_KEY = os.getenv('RESEND_API_KEY')
RESEND_FROM = os.getenv('RESEND_FROM', 'cobranza@settle.example')  # dominio verificado

resp = requests.post(
    'https://api.resend.com/emails',
    headers={'Authorization': f'Bearer {RESEND_API_KEY}'},
    json={
        'from': RESEND_FROM,
        'to': [debtor.contact_email],
        'subject': subject,
        'html': format_html(body, pay_link_url),
        'text': format_text(body, pay_link_url),
        'headers': {
            'List-Unsubscribe': '<mailto:unsubscribe@settle.example>',
            'List-Unsubscribe-Post': 'List-Unsubscribe=One-Click'
        },
        'tags': [
            {'name': 'invoice_id', 'value': invoice_id},
            {'name': 'debtor_id', 'value': debtor.id},
            {'name': 'channel', 'value': 'email'}
        ]
    }
)

if resp.status_code != 200:
    log.error(f"Resend failed: {resp.status_code} {resp.text}")
    return {"status": "error", "reason": "resend_api_error", "details": resp.text}

email_id = resp.json().get('id')
```

### 3. Registrar attempt en DB + ledger

```python
# Attempt: para alimentar p_pago empírico futuro
db.execute("""INSERT INTO attempts
              (invoice_id, debtor_id, channel, outcome, cost_cents, days_overdue, amount_bucket)
              VALUES (?, ?, 'email', NULL, ?, ?, ?)""",
           (invoice_id, debtor.id, 1, invoice.days_overdue, bucket(invoice.amount)))
# outcome=NULL — se actualiza después si hay payment

# Ledger: registrar spend (Resend es prácticamente gratis pero igual lo registramos)
ledger.insert(kind='spend', concept='resend_email',
              amount_cents=-1,  # ~$0.0001 por email
              metadata={
                  'email_id': email_id,
                  'debtor_id': debtor.id,
                  'invoice_id': invoice_id
              })
```

### 4. Helpers de formato

```python
def format_html(body, pay_link):
    return f"""
    <html><body style="font-family: -apple-system, sans-serif; max-width: 600px; margin: 0 auto;">
      <div style="white-space: pre-line; line-height: 1.6;">{body}</div>
      <p style="margin: 24px 0;">
        <a href="{pay_link}" style="display: inline-block; padding: 12px 24px; background: #635bff; color: white; text-decoration: none; border-radius: 6px;">Pagar ahora</a>
      </p>
      <hr style="border: none; border-top: 1px solid #ddd; margin: 24px 0;">
      <p style="color: #888; font-size: 12px;">
        Este correo fue enviado por un asistente de IA. Para no recibir más correos, responde STOP.
      </p>
    </body></html>
    """

def format_text(body, pay_link):
    return f"{body}\n\nPagar ahora: {pay_link}\n\n---\nEste correo fue enviado por un asistente de IA. Para no recibir más correos, responde STOP."
```

### 5. Retornar

```json
{
  "status": "sent",
  "email_id": "re_abc123",
  "channel": "email",
  "debtor_id": "DBT-MORENO",
  "invoice_id": "INV-0121",
  "cost_cents": 1
}
```

## Setup adicional necesario

Para que Resend funcione, hay que:
1. Crear cuenta Resend (free tier: 3,000 emails/mes — más que suficiente para demo).
2. Verificar dominio (puede ser `settle.<TAILNET_ID>.ts.net` vía DNS records — o usar `onboarding@resend.dev` que viene activo en cuentas free para pruebas inmediatas).
3. Configurar SPF/DKIM (Resend lo guía).

**Para H1:** usar `onboarding@resend.dev` (instant) y narrar como "production usa dominio propio".

## Manejo de bounces / opt-outs

- Webhook de Resend `email.bounced` → marcar `debtor.contact_email_invalid=1`.
- Webhook de Resend `email.complained` → marcar `debtor.opt_out=1` automáticamente.
- Si el deudor responde STOP al email (vía email reply): inbound parsing → opt_out.

Este último mecanismo se documenta pero NO se implementa en demo (requeriría inbound email parsing — out of scope 9h).

## Notes
- Resend es prácticamente gratis al volumen del demo. Lo registramos en ledger igual para que el agente vea su unit economics completos.
- Email es el canal "barato" — cuando settle-prioritize decide que un deudor no merece voz, baja a email-only sin pérdida total.
- El header `List-Unsubscribe` con `One-Click` cumple con RFC 8058 y mejora deliverability (Gmail/Yahoo lo exigen desde feb 2024).

## Dependencies
- `RESEND_API_KEY` en `.env`.
- `requests` Python library.
- `settle-qa` (compliance gate).
- `settle-ledger` (spend tracking).

— pavo-Claudio · 30 jun 2026 17:55 CDMX
