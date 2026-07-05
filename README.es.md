# 💸 Settle — el agente que cobra sus propias facturas

> **Tesis ganadora:** casi todos los agentes del hackathon GASTAN. Settle **GANA, decide y protege su propio margen** —
> y es **legalmente deployable**. Cierra el loop económico completo en cámara, con dinero real entrando.

**Hackathon:** Hermes Agent *Accelerated Business* (NVIDIA × Stripe × Nous Research)
**Deadline:** 30-jun 23:59 PT (≈ 01:59 CDMX 1-jul). **Submission:** tweet con video 1–3 min @NousResearch + Discord + Typeform.

---

## Qué es
Un agente autónomo que **opera un negocio de cobranza B2B** (accounts receivable follow-up): persigue las facturas
vencidas **del propio cliente PyME** (con consentimiento), decide por deudor el canal más barato que funciona
(email → SMS → voz), **paga solo** la comunicación e inferencia que consume, y **gana una comisión de éxito real**
sobre cada dólar recuperado, cobrada vía Stripe. Su **P&L late en vivo** y, cuando perseguir a un deudor cuesta
más de lo que rinde, **baja el canal solo** para no perder dinero.

## El loop (cerrado, visible)
```
PyME conecta facturas vencidas
        │
        ▼
[scan-overdue] → [prioritize/DECISIÓN: recovery esperado vs costo de canal]
        │                                  │
   (rentable: voz/SMS)              (no rentable: email-only)  ← pérdida evitada en cámara
        ▼
[place-call / send] ── gasto metered (Twilio/ElevenLabs/inferencia) → debita ledger
        ▼
Deudor paga (Stripe Checkout, LIVE) → webhook entrante REAL
        ▼
[ledger] +recuperado +comisión → margen sube → financia la SIGUIENTE gestión (mismo dólar recicla)
        ▼
footer "Powered by Settle" en cada email → adquiere la siguiente PyME
```

## Las 3 capas (obligatorio usar las 3)
| Capa | Rol en Settle |
|------|---------------|
| 🧠 **Hermes** (Nous) | harness + skills `SKILL.md` que orquestan el loop; snapshot del negocio |
| 🛡️ **NemoClaw** (NVIDIA) | sandbox: allowlist (Stripe/Twilio/ElevenLabs/Resend), credential brokering, trazas ATIF |
| ⚡ **Nemotron 3 Ultra** (NVIDIA) | cerebro: prioriza deudores y decide canal multi-turno; costo metered = parte del COGS |
| 💳 **Stripe** | EARN: `application_fee_amount` / Checkout live (entrante real) · SPEND: Stripe Projects (infra) |

## Blindaje legal (declararlo en el video)
**B2B, facturas PROPIAS, consentimiento previo, disclosure "soy un asistente de IA", opt-out.**
No es cobranza a consumidores de terceros → esquiva **FDCPA / TCPA**. Esto sube "viability" ante un juez de Stripe.

## Estado / índice de docs
- [`ARCHITECTURE.md`](ARCHITECTURE.md) — componentes, data flow, real-vs-faked, corte de "demo mínima ganadora".
- [`BUILD-PLAN.md`](BUILD-PLAN.md) — plan por horas, camino crítico, **access-gate** y escalera de fallback.
- [`DEMO-SCRIPT.md`](DEMO-SCRIPT.md) — guion de video shot-by-shot, narración, takes de respaldo.
- [`SETUP.md`](SETUP.md) — env, claves, comandos, `policy.yaml`, sidecar de webhook.
- [`RISKS.md`](RISKS.md) — registro de riesgos, criterios de kill, decisiones.

**Auto-score objetivo: 24/25** (Usefulness 5 · Viability 5 · Presentation 5 · Earn 5 · Diferenciación 4).
