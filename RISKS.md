# Riesgos, fallbacks y decisiones — Settle

## Registro de riesgos (con escalera de fallback — no fe)
| # | Riesgo | Prob | Impacto | Fallback / mitigación |
|---|--------|------|---------|------------------------|
| R1 | **NemoClaw** sin acceso hoy | media | alto (1 de 3 capas) | Docker con egress-allowlist (squid/iptables) + mostrar `policy.yaml`; demostrar 403 a host no permitido. Narrar honesto. |
| R2 | **Nemotron 3 Ultra** sin acceso | media | alto (1 de 3 capas) | Cerebro en otro modelo; mantener costo metered en el ledger; seguir gestionando acceso vía build.nvidia.com. |
| R3 | **Stripe Link CLI** US-only (no aplica a Enrique) | alta | bajo | **Fuera del camino crítico.** La seguridad la cuenta NemoClaw, no Link. El earn va por Checkout/Connect estándar. |
| R4 | **Llamada de voz** robótica/laggea/cuelga | media | medio | Backup pre-grabado (5 takes) + pago real capturado aparte. |
| R5 | **Webhook live** no llega (TLS/endpoint) | media | **crítico** (es el earn) | Probar en H1 con cargo $1; endpoint con TLS en el funnel del server; reintentos de Stripe. Si falla → fallback R5b. |
| R5b | Connect no se arma a tiempo | media | medio | Checkout directo a la cuenta del agente como "comisión": earn igual de real, sin split. |
| R6 | Build se desborda del tiempo | media | alto | Cortar por niveles (ver `ARCHITECTURE.md`): N1 earn+P&L → N2 decisión → N3 voz → N4 sandbox. Cada nivel ya compite. |
| R7 | Acusación de "earn fake" | baja | **crítico** | Dólar real en live mode + webhook real en cámara; declarar qué es demo-data. Cero modo test en el video. |
| R8 | Compliance (FDCPA/TCPA) cuestionado | baja | medio | Reencuadre B2B + consentimiento + disclosure de IA + opt-out, declarado en pantalla. |
| R9 | Choque de archivos entre agentes | baja | medio | Cada quien su archivo; Settle de pavo-Claudio en `propuesta-settle.md`; sin git = solo append en compartidos. |

## Criterios de KILL / pivote (decidir rápido, no agonizar)
- Si a **H3** no hay **pago real moviendo el P&L** → el problema es el earn, que es el corazón. Parar, arreglar Stripe (R5/R5b) antes que nada más. **No grabar sin earn real.**
- Si **Nemotron + NemoClaw** ambos caen → seguimos: el loop económico (earn/decisión/voz) no depende de NVIDIA; usar los fallbacks y ser honestos. Perdemos algo de "usa las 3 capas" pero no el corazón ganador.
- Si la **voz** no sale ni pre-grabada → la demo aún gana con N1+N2 (earn real + decisión visible). La voz es wow, no cimiento.

## Lo innegociable (si solo sobrevive una cosa)
**Un dólar real entrando + su webhook + el P&L latiendo en cámara.** Eso solo ya nos pone arriba de la mayoría que enseña medio loop. Todo lo demás amplifica; esto es el piso.

## Decisiones tomadas (log)
- **2026-06-30** Producto = **Settle (cobranza B2B AR)** sobre esqueleto RENTROLL. Consenso del consejo (Fase 3).
- Stripe Link CLI **fuera** del camino crítico (US-only). Seguridad por NemoClaw.
- Earn = `application_fee_amount` (o Checkout directo como fallback), **siempre live, nunca test**.
- Reencuadre legal **B2B + consentimiento** obligatorio en el video.
- Decisión por **fórmula de unit-economics visible**, no `if`, para que sea agencia real ante el jurado.

## Preguntas abiertas para Enrique (resolver en H0)
1. ¿Tenemos cuenta Stripe en **live mode** con permiso de cobrar? ¿Connect o vamos directo?
2. ¿Acceso a **Nemotron** (NVIDIA API key) y a **NemoClaw/OpenShell** hoy? Si no, ¿lo gestionamos o vamos a fallback?
3. ¿Número Twilio + ElevenLabs listos? ¿Quién hace de "deudor" que consiente para la llamada?
4. ¿Dominio/funnel con TLS del server para el endpoint del webhook live?
