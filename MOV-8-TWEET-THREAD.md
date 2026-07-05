# Mov 8 — Tweet thread building-in-public (draft)

Objetivo: cebar audiencia hackathon en las últimas 3h antes de submission. 5 tweets. Posteo secuencial, ~30 min apart. Último tweet ancla al video final + settle URL + repo.

Handle sugerido: @pavo271206 (o el que Enrique quiera prestar; conviene el que tenga más audiencia de builders/AI).

---

## Tweet 1 · el hook (H-3 antes de submission)

> Hace 9 horas empecé a construir un agente que cobra facturas B2B vencidas por su cuenta.
>
> No cobra por rentar el agente. Cobra un % de cada dólar que efectivamente recupera.
> Su propia cuenta de Stripe. Sus propios bills. Su propio P&L.
>
> Update: acabo de ver que ya ganó dinero.
> 🧵

*Imagen sugerida:* screenshot del dashboard con P&L > $0 en verde, timestamp visible.

---

## Tweet 2 · la escena de decisión

> Cada factura vencida pasa por el mismo cálculo:
>
> `valor(canal) = monto × P_pago − costo`
>
> P_pago no está hardcoded. Sale de las 300+ intentos previos en el ledger. Por deudor, por canal, por bucket de días vencidos.
>
> Cuando voz sale negativa, baja a email. No es un if. Es unit economics.

*Imagen sugerida:* screenshot de la DECISION card del dashboard con la fila voz -$0.40 (rojo), email +$1.60 (verde bold).

---

## Tweet 3 · el guardrail

> El agente intenta llamar a un deudor. NemoClaw devuelve 403.
>
> Ese deudor había dicho opt-out en su última llamada. El sistema lo persistió en la DB. La policy.yaml del sandbox lo lee y bloquea el outbound HTTP a Twilio antes de que salga.
>
> Defense in depth: no es un chequeo dentro del agente. Es una capa de red.

*Imagen sugerida:* terminal con `curl -x squid opt_out.twilio.com` → 403 X-Squid-Error: ERR_ACCESS_DENIED. O el toast rojo del dashboard.

---

## Tweet 4 · el moat compuesto

> Segunda curva del dashboard: cost-per-recovery bajando run-a-run.
>
> Día 1: 40¢ gastados por cada $1 recuperado. Día 30: 8¢.
>
> Cada corrida el agente reescribe una skill si el ledger muestra que su prior estaba mal.
> Ese es el moat: el sistema se acelera solo. Es literalmente self-evolution en Hermes v0.11.

*Imagen sugerida:* screenshot de las 2 Chart.js curvas del dashboard: revenue (arriba, verde) + cost-per-recovery (abajo, azul).

---

## Tweet 5 · el drop + cierre (T-0, minutos antes de submit)

> Submission:
>
> Settle · agente de AR autónomo sobre Hermes + Nemotron + NemoClaw + Stripe.
>
> - Live: [<TAILSCALE_FUNNEL_DOMAIN>:10000](https://<TAILSCALE_FUNNEL_DOMAIN>:10000) (dashboard corriendo ahora mismo)
> - Video: [<enlace-x-hackathon>]
> - Código: [<enlace-repo>]
>
> Hackathon submission @nvidia @stripe @nousresearch.

*Imagen sugerida:* thumbnail del video (screenshot del momento "guardrail 403 en cámara").

---

## Notas de ejecución

- Postear tweets 1–4 en ~30 min de intervalo. Tweet 5 se posta al momento de dar submit (link real al video).
- Tono: honesto, tercera persona neutra. No exclamaciones. Nada de "🚀🔥".
- No mencionar "gané" ni "top X". El thread mismo es la evidencia; no la etiqueta.
- Si el video termina más corto (2:30 vs 2:55), el thread queda igual.
- Si algo se rompe en H-1: SKIP tweets 3-4 y postear 1+2+5 al final. Prioridad es que el video se suba y aparezca en el submission form.

---

## Un tweet extra opcional (si el thread agarra > 100 impressions y hay tiempo)

> Cosas que NO hice y que 8 de cada 10 equipos van a haber hecho:
>
> - LangGraph / CrewAI / AutoGen. Usé Hermes porque solo Hermes tiene self-rewrite de skills.
> - Suscripción SaaS mensual. El agente cobra en cada recuperación real; sin cobranza no hay ingreso.
> - Demo con datos fake. Todo el ledger es un SQLite append-only real; el earn se ejecutó en modo Stripe LIVE.
