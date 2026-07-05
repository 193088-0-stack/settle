# Guion de video — Settle (target 2:40–2:55)

**Spine:** "La mayoría de los agentes solo GASTAN. Este GANA, decide, y protege su propio margen — y es legalmente deployable."
**Formato:** split-screen. Izq = acción (terminal/voz). Der = **dashboard P&L latiendo**. Centro = tarjeta DECISIÓN cuando toca.
**Regla de oro:** todo lo que diga "$" en cámara que sea real o claramente etiquetado como demo-data. **Cero modo test.**

---

### 0:00–0:12 — Gancho
- *Visual:* dashboard en **$0.00**, sandbox NemoClaw con allowlist + ATIF "on".
- *VO:* "Le di a un AI una cuenta de Stripe y cero dólares. No le dije que gastara. Le dije que **ganara**."

### 0:12–0:35 — El negocio + el blindaje
- *Visual:* conecta a *Acme Distribución SA* → `scan-overdue` lista 5 facturas vencidas (consentidas).
- *VO:* "Settle cobra facturas B2B vencidas — de tus propios clientes, con consentimiento y aviso de que es IA. Nada de cobranza a terceros; esto sí se puede desplegar."

### 0:35–0:55 — La DECISIÓN (agencia + pérdida real)
- *Visual:* tarjeta DECISIÓN con números reales: deudor X → `valor(voz)= $40×0.02 − $1.20 = −$0.40` → **baja a email-only**. Margen rojo→verde.
- *VO:* "Para este deudor, una llamada cuesta más de lo que recuperaría. El agente lo calcula y **baja de canal solo**. Puede perder dinero — y elige no hacerlo."

### 0:55–1:50 — La VOZ + el EARN real (el corazón)
- *Visual:* `place-call` al deudor A. **Audio real** de la llamada: el agente se identifica como asistente de IA, negocia cortés, manda pay link. A **paga en vivo** → **webhook real** → P&L **salta** (+recuperado, +comisión). Antes ya latió el gasto (voz+inferencia) en rojo → **margen neto** claro.
- *VO:* "Llama, negocia y cierra. Cuando el deudor paga, Stripe confirma por webhook **real** y la comisión del agente entra **sola**."

### 1:50–2:20 — El loop cierra (mismo dólar recicla)
- *Visual:* el saldo de comisión recién entrado **financia la siguiente gestión** (sale de margen → costo del próximo envío). Footer "Powered by Settle" en el email a los demás deudores.
- *VO:* "Lo que recupera financia la siguiente cobranza. El mismo dólar trabaja otra vez. Y cada email firma su propio canal de crecimiento."

### 2:20–2:40 — Seguridad/auditoría + escala
- *Visual:* traza **ATIF** de un movimiento de dinero; intento a host no-allowlisted → **403**; `hermes snapshot` ("clónalo por PyME").
- *VO:* "Corre en NemoClaw: nunca toca las llaves, solo habla con Stripe y sus canales, y cada peso queda auditado. Y se clona at any scale."

### 2:40–2:55 — Cierre
- *Visual:* P&L neto positivo, logos NVIDIA · Stripe · Nous.
- *VO:* "Earn, spend, decide, recupera, repite. Autónomo. Auditado. Con margen. Y deployable. **@NousResearch**"

---

## Plan de respaldo de la llamada
- Si la voz falla en vivo: cortar al **take pre-grabado** (mismo audio, deudor consintió). El pago posterior sigue siendo real.
- Tener 5 takes y un pago de respaldo ya capturado por si el deudor "real" se cae.

## Writeup / tweet (borrador)
> 🧵 Le dimos a un agente Hermes una cuenta de Stripe y $0. **Settle** cobra facturas B2B vencidas de forma autónoma:
> prioriza deudores con Nemotron, **decide el canal por unit-economics** (y baja el canal que pierde plata),
> llama con voz, y **se cobra su comisión vía Stripe cuando recupera** — todo dentro de NemoClaw (nunca toca las llaves).
> Earn real, no simulado. B2B con consentimiento = deployable. @NousResearch @stripe @NVIDIAAI
> [video] [repo/notes]
