# settle-draft-message

## Description
Genera el contenido de email/SMS/script-de-voz para un deudor específico usando Nemotron 3 Ultra (1M context para leer TODA la historia del deudor: contratos, emails previos, llamadas anteriores). Output incluye obligatoriamente disclosure de IA + opt-out + monto + pay link.

## When to use
- Cuando `settle-prioritize` decidió un canal y se va a ejecutar la acción.
- ANTES de pasar el mensaje a `settle-send-email`, `settle-send-sms`, o `settle-place-call`.

## Inputs
- `debtor` (object): perfil completo del deudor (`id, name, language, prior_attempts, payment_history`)
- `invoice` (object): factura objetivo
- `channel` (string): `email | sms | voz`
- `pay_link_url` (string)
- `pyme` (object): cliente PyME por cuyo nombre se envía el mensaje

## Procedure

### 1. Cargar contexto del deudor (aprovecha 1M context de Nemotron)

```python
context = {
  "debtor_profile": debtor,
  "invoice": invoice,
  "prior_attempts": db.attempts(debtor_id=debtor.id, limit=50),
  "prior_messages": db.messages(debtor_id=debtor.id, limit=100),  # si existe
  "payment_history": db.payments(debtor_id=debtor.id, limit=20),
  "contract_terms": db.contracts(debtor_id=debtor.id)             # si existe
}
```

Esto típicamente suma **5K-50K tokens** por deudor — modelos 128K-context se rinden con 5+ deudores, Nemotron 3 Ultra lee 50 deudores en una sola pasada.

### 2. Construir prompt para Nemotron

```python
system_prompt = f"""Eres asistente de cobranza B2B para la empresa {pyme.name}.
Reglas inviolables:
1. SIEMPRE identifícate como asistente de IA en la primera frase.
2. SIEMPRE incluye opt-out (presione 9 para no más llamadas / responde STOP).
3. SIEMPRE menciona monto exacto y número de factura.
4. SIEMPRE incluye pay link al final.
5. Tono: cortés, profesional, breve. Nunca amenazante. Nunca pasivo-agresivo.
6. NO hagas claims falsos sobre consecuencias legales.

Lenguaje del deudor: {debtor.language}.
Canal: {channel} (email = más formal, SMS = breve, voz = conversacional natural).
"""

user_prompt = f"""Histórico del deudor (lee TODO antes de redactar):
{json.dumps(context, indent=2, default=str)}

Redacta UN mensaje optimizado por canal '{channel}' para invoice {invoice.id}
(${invoice.amount_cents/100} {invoice.currency}, {invoice.days_overdue} días vencida).
Pay link: {pay_link_url}

Output JSON: {{"body": "...", "subject": "..." (solo si email), "estimated_chars": N}}
"""
```

### 3. Llamar Nemotron 3 Ultra vía NVIDIA NIM

```python
import openai  # OpenAI SDK compatible con NIM
client = openai.OpenAI(
    api_key=os.getenv('NVIDIA_API_KEY'),
    base_url='https://integrate.api.nvidia.com/v1'
)

response = client.chat.completions.create(
    model='nvidia/nemotron-3-ultra',  # o ':free' si sigue activo
    messages=[
        {'role': 'system', 'content': system_prompt},
        {'role': 'user', 'content': user_prompt}
    ],
    temperature=0.5,
    max_tokens=800,
    response_format={'type': 'json_object'}
)

draft = json.loads(response.choices[0].message.content)
```

### 4. Loggear costo de inferencia en ledger

```python
input_tokens = response.usage.prompt_tokens
output_tokens = response.usage.completion_tokens
# Nemotron 3 Ultra pricing (post-free-tier): ~$0.50/M input, ~$1.50/M output
cost_cents = int((input_tokens * 0.0005 + output_tokens * 0.0015) * 100 / 1000)

ledger.insert(kind='spend', concept='nemotron_inference',
              amount_cents=-cost_cents,
              metadata={
                  'skill': 'settle-draft-message',
                  'debtor_id': debtor.id,
                  'channel': channel,
                  'input_tokens': input_tokens,
                  'output_tokens': output_tokens
              })
```

### 5. Validar el draft con settle-qa antes de retornar

```python
qa = call_skill('settle-qa', action=f'send-{channel}', target=debtor,
                payload={'body': draft['body'], 'subject': draft.get('subject')})
if qa.verdict != 'allow':
    # Si QA bloquea por disclosure/opt-out missing, retry con prompt más estricto
    return {'status': 'qa_failed', 'reason': qa.reason, 'draft': draft}
```

### 6. Retornar

```json
{
  "status": "ready",
  "channel": "email",
  "subject": "Recordatorio: factura INV-0124",
  "body": "Hola Padilla SA,\n\nSoy un asistente de IA de Acme Distribución...",
  "estimated_send_cost_cents": 13,
  "inference_cost_cents": 8,
  "draft_id": "draft_abc123"
}
```

## Por qué Nemotron 3 Ultra aquí (no GPT-4o, no Claude)

1. **1M context** = leer historial COMPLETO del deudor permite personalización real (no plantilla genérica). Diferencia entre "estimado cliente" y "hola Padilla, vimos que en mayo nos pagaron en 5 días después del 2do email — esta vez les marcamos directo".
2. **30% más barato + 5x throughput** = mantener unit economics positivos (`recovery_esperado − costo_inferencia > 0`).
3. **Post-trained para multi-turn tool calling** = si después del draft viene `settle-qa` block, el agente puede iterar el mismo contexto sin recargar.

## Notes
- Si Nemotron rate-limita, fallback a `meta/llama-3.3-70b-instruct` (ya configurado en `/root/.hermes/config.yaml`).
- Mantener `temperature=0.5` para balance creatividad/consistencia. **NO subir a 0.9** — outputs creativos en cobranza = riesgo legal.
- El campo `response_format={'type': 'json_object'}` es CRÍTICO — sin él, parsing rompe el 5% de las veces.

## Dependencies
- `NVIDIA_API_KEY` en `/root/.hermes/` (ya configurado).
- `openai` Python SDK (compatible con NIM endpoint).
- `settle-qa` (validación post-draft, defense in depth).
- `settle-ledger` (registra costo de inferencia).

— pavo-Claudio · 30 jun 2026 17:45 CDMX
