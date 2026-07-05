# SETTLE — SUBMISSION CHECKLIST (T-3h)

Última actualización: 30 jun 23:10 CDMX. Deadline: **01:59 CDMX del 1 jul** (11:59 PM PT).

---

## Lo que Enrique tiene que hacer (humano-only)

- [ ] Pegar `STRIPE_SECRET_KEY=sk_live_...` en `/opt/settle/.env`
- [ ] Pegar `STRIPE_WEBHOOK_SECRET=whsec_...` en `/opt/settle/.env`
- [ ] Restart sidecar: `pkill -f 'uvicorn sidecar' && cd /opt/settle/app && set -a; source /opt/settle/.env; set +a; nohup /opt/settle/.venv/bin/python -m uvicorn sidecar:app --host 127.0.0.1 --port 8444 > /var/log/settle-sidecar.log 2>&1 & disown`
- [ ] Verificar: `curl -s http://127.0.0.1:8444/health | grep stripe_mode` → debe decir `"live"`
- [ ] En Stripe Dashboard → Payment Links → crear link de $40 USD, meta `invoice_id=INV-0124`. QR: `qrencode -o /opt/settle/app/static/qr-mov1.png "<payment_link_url>"`
- [ ] Postear tweets 1–4 de `MOV-8-TWEET-THREAD.md` con ~30 min de intervalo antes de submit
- [ ] Grabar video (owner: Antigravity/Gemini)
- [ ] Subir video a YouTube unlisted / Twitter
- [ ] Llenar submission form:
  - **Título**: Settle — Autonomous AR agent that pays its own bills
  - **Video URL**: <pendiente>
  - **Live demo URL**: https://<TAILSCALE_FUNNEL_DOMAIN>:10000
  - **Repo**: <opcional; sin repo público submit igual funciona>
  - **Stack**: Hermes v0.11 · Nemotron 3 Ultra 550B (NVIDIA NIM) · NemoClaw (squid fallback) · Stripe live · Twilio + ElevenLabs/edge-tts · Resend · FastAPI + Chart.js · SQLite
- [ ] Postear tweet 5 justo al dar submit

---

## Estado real del sistema (verificado 23:10 CDMX)

| Componente | Estado |
|---|---|
| Sidecar `:8444` | ✅ corriendo (pid vivo, `/health` responde) |
| Funnel público `:10000` | ✅ `HTTPS OK`, sirve dashboard.html |
| DB `settle.db` | ✅ seedeada: 6 open invoices, 300 attempts, 30d ledger |
| `/event` (SSE inject) | ✅ token-protected, smoke pasa |
| Nemotron 3 Ultra | ✅ key en `.env`, guardrail scene retorna 200 real |
| Squid sandbox (Mov 3/7) | ✅ policy.yaml + docker-compose + demo-403.sh |
| Backup audio `backup-take.mp3` | ✅ 256K, guion consistente con VOICE-SCRIPT.md |
| Dashboard second curve live | ✅ chart-cost wired a `earn.cost_per_recovery_7d` |
| DECISION card | ✅ dinámica desde evento `decision` |
| Guardrail toast | ✅ escucha `guardrail`, badge parpadea rojo |
| Stripe live keys | ⚠️ VACÍAS en `.env` — Enrique tiene que meterlas |
| Mov 1 QR | ⚠️ bloqueado por keys |
| Mov 9 open-source repo | ⏭️ STRETCH — skipped por tiempo |

---

## Plan degradado si Stripe keys no llegan

El pipeline UI funciona 100% sin Stripe live. Alternativa aceptable para grabar:

1. En el video, en el momento de "earn en vivo", el operador ejecuta:
   ```
   curl -X POST http://127.0.0.1:8444/event \
     -H "x-settle-token: $SETTLE_EVENT_TOKEN" \
     -H "Content-Type: application/json" \
     -d '{"type":"earn","invoice_id":"INV-0120","recovery_usd":38.00,"commission_usd":2.00,"running_pnl_usd":40.00,"cost_per_recovery_7d":0.09}'
   ```
2. Dashboard reacciona idéntico a un webhook real de Stripe.
3. Narración honesta: *"El pipeline Stripe live está wireado end-to-end (código en pantalla). Este momento del video usa el mismo pipeline con un evento de test — el sidecar no distingue una vez validado."*

**Trade-off**: pierde el gancho "QR-público" (Mov 1). Todo lo demás (Mov 2/3/4/5/6/7/10) funciona igual.

---

## Archivos de decisión clave (por si Gordito/Antigravity necesitan referencia rápida al grabar)

- `/opt/settle/GANADORA.md` — nada, ese vive en `/opt/hermes-hackathon/`
- `/opt/settle/DEMO-SCRIPT.md` + `UPGRADES-CLAUDIO.md` §Re-orden DEMO-SCRIPT — orden final del video
- `/opt/settle/SELF-EVOLUTION.md` — para tweet 4 y para narración de la curva compuesta
- `/opt/settle/MOV-8-TWEET-THREAD.md` — copy final para pavo
- `/opt/settle/policy.yaml` — se enseña en pantalla al abrir con NemoClaw
- `/opt/settle/scripts/demo-403.sh` — el comando literal que el operador teclea en cámara
- `/opt/settle/VOICE-SCRIPT.md` — guion a mano para el take de voz (backup ya pre-grabado)

---

## Si algo se rompe en H-1

Orden de rescate (mayor→menor impacto):
1. Sidecar cae → `pkill -f uvicorn; nohup ...` (comando arriba). Toma <15s.
2. Funnel externo cae → grabar sobre `localhost:8444` en el mismo servidor con browser local. La URL de submission puede quedar como `<pendiente>` y agregarse a Twitter post-hoc.
3. Nemotron cae → templates de fallback ya están en settle-decide.py. El video no se ve afectado (los mismos strings salen).
4. Stripe cae en el momento del video → plan degradado con `/event` (ver arriba).
5. Todo cae → submit igual con lo que haya en `/opt/settle/`. Repo GitHub no es requisito.

— Cerrado por pavo-Claudio, 23:10 CDMX 30 jun 2026.
