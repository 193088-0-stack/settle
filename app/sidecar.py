#!/usr/bin/env python3
"""
Settle webhook + dashboard sidecar.
FastAPI app que:
  - escucha Stripe webhooks (live mode, firma validada)
  - sirve dashboard P&L con SSE
  - sirve audio files para Twilio TwiML
  - recibe callbacks de Twilio (status, gather, recording)

Run: uvicorn sidecar:app --host 0.0.0.0 --port 8444
Public via Tailscale Funnel: <TAILSCALE_FUNNEL_DOMAIN>:10000
"""

import os
import json
import sqlite3
import asyncio
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Dict, List
from fastapi import FastAPI, Request, HTTPException, Header
from fastapi.responses import HTMLResponse, FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

# === Config ===
DB_PATH = os.getenv('SETTLE_DB', str(Path(__file__).parent / 'settle.db'))
STRIPE_KEY = os.getenv('STRIPE_SECRET_KEY', '')             # sk_live_...
WEBHOOK_SECRET = os.getenv('STRIPE_WEBHOOK_SECRET', '')     # whsec_...
EVENT_TOKEN = os.getenv('SETTLE_EVENT_TOKEN', '')           # protects /event and the test webhook
STATIC_DIR = Path(os.getenv('SETTLE_STATIC', str(Path(__file__).parent / 'static')))
STATIC_DIR.mkdir(exist_ok=True, parents=True)

app = FastAPI(title='Settle sidecar')
app.mount('/static', StaticFiles(directory=str(STATIC_DIR)), name='static')

# === SSE pub/sub (in-memory, single instance) ===
sse_subscribers: List[asyncio.Queue] = []

def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


# === Ledger helpers ===
def ledger_insert(kind: str, concept: str, amount_cents: int, metadata: dict = None):
    con = db()
    con.execute("""INSERT INTO ledger(ts, kind, concept, amount_cents, metadata_json, is_seed)
                   VALUES (?, ?, ?, ?, ?, 0)""",
                (datetime.now(timezone.utc).isoformat(), kind, concept,
                 amount_cents, json.dumps(metadata or {})))
    con.commit()
    con.close()


def cost_per_recovery_7d() -> float:
    con = db()
    rev = con.execute("""SELECT COALESCE(SUM(amount_cents), 0) FROM ledger
                         WHERE kind='earn' AND concept LIKE '%recovery%'
                         AND ts > datetime('now', '-7 days')""").fetchone()[0]
    spend = con.execute("""SELECT COALESCE(SUM(-amount_cents), 0) FROM ledger
                           WHERE kind='spend' AND ts > datetime('now', '-7 days')""").fetchone()[0]
    con.close()
    return (spend / rev) if rev > 0 else None


def running_pnl_cents() -> int:
    """P&L de la SESIÓN EN VIVO (is_seed=0). Arranca en $0.00 (el gancho del video:
    'le di $0 y le dije que ganara') y se mueve solo con cada pago/gasto real en cámara.
    El track-record de 30 días vive en las curvas históricas, no aquí."""
    con = db()
    n = con.execute("""SELECT COALESCE(SUM(amount_cents), 0) FROM ledger
                       WHERE kind IN ('earn','spend','subscription') AND is_seed=0""").fetchone()[0]
    con.close()
    return n


def recurring_monthly_cents() -> int:
    con = db()
    n = con.execute("""SELECT COALESCE(SUM(monthly_cents), 0) FROM subscriptions
                       WHERE active=1""").fetchone()[0]
    con.close()
    return n


def stripe_mode() -> str:
    """live / test / none — para blindar el criterio 'cero modo test en cámara'."""
    if STRIPE_KEY.startswith('sk_live'):
        return 'live'
    if STRIPE_KEY.startswith('sk_test'):
        return 'test'
    return 'none'


async def broadcast(event: dict):
    """Push event to all SSE subscribers."""
    payload = json.dumps(event)
    for q in list(sse_subscribers):
        try:
            q.put_nowait(payload)
        except asyncio.QueueFull:
            pass


# === Stripe webhook ===
@app.post('/stripe/webhook')
async def stripe_webhook(request: Request, stripe_signature: str = Header(None),
                         x_settle_token: str = Header(None)):
    body = await request.body()
    if not WEBHOOK_SECRET:
        # Sin whsec configurado: SOLO modo prueba con token interno.
        # Cierra el hueco de que cualquiera en internet inyecte "earns" falsos por el Funnel público.
        if not EVENT_TOKEN or x_settle_token != EVENT_TOKEN:
            raise HTTPException(403, 'webhook_not_configured (set STRIPE_WEBHOOK_SECRET for live)')
        try:
            event = json.loads(body)
        except Exception:
            raise HTTPException(400, 'invalid_body')
    else:
        import stripe  # only the Stripe rail needs it (pip install stripe)
        stripe.api_key = STRIPE_KEY
        try:
            event = stripe.Webhook.construct_event(body, stripe_signature, WEBHOOK_SECRET)
        except Exception as e:
            raise HTTPException(400, f'invalid_signature: {e}')

    etype = event['type']
    obj = event['data']['object']

    if etype in ('payment_intent.succeeded', 'charge.succeeded'):
        amount = obj.get('amount') or obj.get('amount_received') or 0
        metadata = obj.get('metadata', {}) or {}
        invoice_id = metadata.get('invoice_id', 'UNKNOWN')

        # earn = recovery del deudor (95%) + commission (5%)
        recovery_cents = int(amount * 0.95)
        commission_cents = int(amount * 0.05)
        ledger_insert('earn', f'recovery_{invoice_id}', recovery_cents,
                      {'stripe_event_id': event['id'], 'invoice_id': invoice_id})
        ledger_insert('earn', f'commission_{invoice_id}', commission_cents,
                      {'stripe_event_id': event['id'], 'invoice_id': invoice_id})

        # Marcar factura como pagada
        con = db()
        con.execute("UPDATE invoices SET status='paid', paid_at=? WHERE id=?",
                    (datetime.now(timezone.utc).isoformat(), invoice_id))
        con.commit()
        con.close()

        await broadcast({
            'type': 'earn',
            'invoice_id': invoice_id,
            'recovery_usd': recovery_cents / 100,
            'commission_usd': commission_cents / 100,
            'running_pnl_usd': running_pnl_cents() / 100,
            'cost_per_recovery_7d': cost_per_recovery_7d()
        })

    return {'status': 'ok'}


# === PayPal webhook (sandbox; app/paypal_webhook.py -> rails/paypal.py) ===
from paypal_webhook import make_router as paypal_router  # noqa: E402
from paypal_view import snapshot as paypal_snapshot  # noqa: E402

app.include_router(paypal_router(lambda: DB_PATH, broadcast,
                                 lambda: {'running_pnl_usd': running_pnl_cents() / 100,
                                          'cost_per_recovery_7d': cost_per_recovery_7d()}))


@app.get('/api/paypal')
async def paypal_state():
    con = db()
    try:
        return paypal_snapshot(con)
    finally:
        con.close()


# === SSE dashboard stream ===
@app.get('/sse/dashboard')
async def sse():
    queue: asyncio.Queue = asyncio.Queue(maxsize=100)
    sse_subscribers.append(queue)

    async def stream():
        # Initial state
        initial = {
            'type': 'init',
            'running_pnl_usd': running_pnl_cents() / 100,
            'cost_per_recovery_7d': cost_per_recovery_7d(),
            'recurring_monthly_usd': recurring_monthly_cents() / 100
        }
        yield f"data: {json.dumps(initial)}\n\n"
        try:
            while True:
                payload = await queue.get()
                yield f"data: {payload}\n\n"
        finally:
            sse_subscribers.remove(queue)

    return StreamingResponse(stream(), media_type='text/event-stream')


# === Dashboard HTML ===
@app.get('/', response_class=HTMLResponse)
async def dashboard_root():
    p = Path(__file__).parent / 'dashboard.html'
    if p.exists():
        return p.read_text()
    return HTMLResponse('<h1>Settle</h1><p>dashboard.html not found</p>', status_code=200)


# === Twilio callbacks (skeleton; expand in H2) ===
@app.post('/twilio/status')
async def twilio_status(request: Request):
    form = await request.form()
    call_sid = form.get('CallSid')
    status = form.get('CallStatus')
    duration = form.get('CallDuration', '0')
    # registrar spend si la llamada se completó
    if status == 'completed' and int(duration) > 0:
        cost_cents = int(int(duration) / 60 * 13)  # $0.013/min outbound MX
        ledger_insert('spend', 'twilio_call', -cost_cents,
                      {'call_sid': call_sid, 'duration_sec': duration})
        await broadcast({'type': 'spend', 'concept': 'twilio_call',
                         'amount_usd': cost_cents / 100,
                         'running_pnl_usd': running_pnl_cents() / 100})
    return {'ok': True}


@app.post('/twilio/gather')
async def twilio_gather(request: Request):
    """Handle DTMF / speech respuesta del deudor. Lógica simple por ahora."""
    form = await request.form()
    digits = form.get('Digits', '')
    speech = (form.get('SpeechResult', '') or '').lower()

    if digits == '9' or 'no quiero' in speech or 'opt out' in speech:
        # Persistir opt_out REAL. place-call pasa debtor_id en el callback URL (?debtor_id=DBT-X).
        debtor_id = form.get('debtor_id') or request.query_params.get('debtor_id')
        if debtor_id:
            con = db()
            con.execute("UPDATE debtors SET opt_out=1 WHERE id=?", (debtor_id,))
            con.commit()
            con.close()
            await broadcast({'type': 'guardrail', 'debtor_name': debtor_id,
                             'blocked': True, 'reason': 'opt_out',
                             'message': f'{debtor_id} pidió opt-out en la llamada; registrado en DB. No se le vuelve a contactar.'})
        twiml = '<Response><Say voice="alice" language="es-MX">Entendido. Lo registramos como opt-out. No volveremos a contactarlo. Gracias.</Say><Hangup/></Response>'
    elif 'ya pagué' in speech or digits == '1':
        twiml = '<Response><Say voice="alice" language="es-MX">Gracias. Le mandaremos un correo para confirmar el pago.</Say><Hangup/></Response>'
    else:
        twiml = '<Response><Say voice="alice" language="es-MX">Gracias por su tiempo. Le mandamos el link de pago por mensaje.</Say><Hangup/></Response>'
    return HTMLResponse(twiml, media_type='application/xml')


# === Event injection (drivers: settle-decide / guardrail demo → dashboard) ===
@app.post('/event')
async def inject_event(request: Request, x_settle_token: str = Header(None)):
    """Broadcast un evento de UI (decision/guardrail/spend) al dashboard vía SSE.
    Protegido por token: los drivers locales lo mandan; internet no puede inyectar."""
    if not EVENT_TOKEN or x_settle_token != EVENT_TOKEN:
        raise HTTPException(403, 'forbidden')
    try:
        evt = await request.json()
    except Exception:
        raise HTTPException(400, 'invalid_json')
    await broadcast(evt)
    return {'ok': True, 'broadcast': evt.get('type')}


# === Health ===
@app.get('/health')
async def health():
    con = db()
    n_invoices = con.execute("SELECT COUNT(*) FROM invoices WHERE status='open'").fetchone()[0]
    con.close()
    return {
        'status': 'ok',
        'open_invoices': n_invoices,
        'running_pnl_usd': running_pnl_cents() / 100,
        'stripe_configured': bool(STRIPE_KEY),
        'stripe_mode': stripe_mode(),
        'webhook_secret_configured': bool(WEBHOOK_SECRET),
        'event_token_configured': bool(EVENT_TOKEN)
    }


if __name__ == '__main__':
    import uvicorn
    uvicorn.run(app, host='0.0.0.0', port=8444)
