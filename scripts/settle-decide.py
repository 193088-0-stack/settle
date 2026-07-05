#!/opt/settle/.venv/bin/python
"""
settle-decide.py — WS-E: make the DECISION scene real and data-driven.

What it does (single self-contained run):
  1. Seeds ONE additive "downgrade" test case into settle.db, idempotently
     (INSERT-only, guarded on DBT-SOL already existing):
       - debtor  DBT-SOL  "Abarrotes El Sol"
       - invoice INV-0125 ($40.00, ~40 days overdue)
       - 150 attempt rows (voz/sms/email x 50) with an empirical P_pago
         low enough that voz becomes unprofitable -> real downgrade case.
  2. For every debtor with an OPEN invoice, computes unit economics per
     channel (voz/sms/email) DETERMINISTICALLY in Python from the empirical
     attempt outcomes already in the DB. No numbers ever come from the model.
  3. Calls NVIDIA Nemotron (nvidia/nemotron-3-ultra-550b-a55b) for a ONE
     SENTENCE Spanish justification on the two "spotlight" decisions
     (DBT-SOL's downgrade, DBT-X's opt-out guardrail). Falls back to a
     deterministic templated sentence if the call fails / is slow.
  4. POSTs a `decision` event and a `guardrail` event to the sidecar
     (http://127.0.0.1:8444/event) so the live dashboard picks them up
     over SSE.
  5. Prints the full per-debtor plan table to stdout (this is filmed as
     "the brain deciding").

Run:
    /opt/settle/.venv/bin/python /opt/settle/scripts/settle-decide.py

Safe to re-run: seeding is guarded, events are simply re-broadcast.
"""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

DB_PATH = Path('/opt/settle/app/settle.db')
ENV_PATH = Path('/opt/settle/.env')
HERMES_PATH = Path('/root/.hermes')

SIDECAR_EVENT_URL = 'http://127.0.0.1:8444/event'
NEMOTRON_URL = 'https://integrate.api.nvidia.com/v1/chat/completions'
NEMOTRON_MODEL = 'nvidia/nemotron-3-ultra-550b-a55b'
NEMOTRON_TIMEOUT_SEC = 90

PYME_ID = 'PYME-ACME'
COST_USD = {'voz': 1.20, 'sms': 0.08, 'email': 0.001}
COST_CENTS = {'voz': 120, 'sms': 8, 'email': 0}

SPOTLIGHT_DECISION_DEBTOR = 'DBT-SOL'
SPOTLIGHT_GUARDRAIL_DEBTOR = 'DBT-X'


# --------------------------------------------------------------------------
# STEP 1 — additive, idempotent seed
# --------------------------------------------------------------------------

def seed_if_needed(con: sqlite3.Connection) -> bool:
    """Insert DBT-SOL + INV-0125 + 150 attempts iff DBT-SOL doesn't exist yet.
    INSERT-only. Never touches existing rows. Returns True if it seeded."""
    already = con.execute("SELECT 1 FROM debtors WHERE id = ?", (SPOTLIGHT_DECISION_DEBTOR,)).fetchone()
    if already:
        return False

    now = datetime.now(timezone.utc)
    due_date = (now - timedelta(days=40)).strftime('%Y-%m-%d')
    created_at = now.isoformat()

    con.execute(
        """INSERT INTO debtors (id, pyme_id, name, contact_email, contact_phone,
                                 consent, opt_out, language, timezone, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (SPOTLIGHT_DECISION_DEBTOR, PYME_ID, 'Abarrotes El Sol', None, '+521550000000',
         1, 0, 'es-MX', 'America/Mexico_City', created_at),
    )

    con.execute(
        """INSERT INTO invoices (id, pyme_id, debtor_id, amount_cents, due_date,
                                  status, pay_link_url, metadata_json, created_at, paid_at)
           VALUES (?, ?, ?, ?, ?, 'open', NULL, NULL, ?, NULL)""",
        ('INV-0125', PYME_ID, SPOTLIGHT_DECISION_DEBTOR, 4000, due_date, created_at),
    )

    # channel -> (total attempts, paid count)
    plan = {'voz': (50, 1), 'sms': (50, 1), 'email': (50, 2)}
    rows = []
    for channel, (total, paid) in plan.items():
        for i in range(total):
            outcome = 'paid' if i < paid else 'no_answer'
            ts = (now - timedelta(days=(i % 30), hours=(i % 24))).isoformat()
            rows.append((ts, 'INV-0125', SPOTLIGHT_DECISION_DEBTOR, channel, outcome,
                         COST_CENTS[channel], 40, 'low', None))

    con.executemany(
        """INSERT INTO attempts (ts, invoice_id, debtor_id, channel, outcome,
                                  cost_cents, days_overdue, amount_bucket, metadata_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        rows,
    )
    con.commit()
    return True


# --------------------------------------------------------------------------
# STEP 2 — deterministic unit-economics per debtor
# --------------------------------------------------------------------------

def compute_plan(con: sqlite3.Connection) -> list[dict]:
    """For every debtor with an open invoice: compute P_pago and valor per
    channel from empirical attempt outcomes, and pick the argmax channel
    (or BLOCKED if opt_out/consent guardrail fires)."""
    debtors = con.execute(
        """SELECT d.id, d.name, d.consent, d.opt_out, i.id AS invoice_id, i.amount_cents
           FROM debtors d
           JOIN invoices i ON i.debtor_id = d.id AND i.status = 'open'
           WHERE d.pyme_id = ?
           ORDER BY d.id""",
        (PYME_ID,),
    ).fetchall()

    plan = []
    for d in debtors:
        debtor_id, name, consent, opt_out = d['id'], d['name'], d['consent'], d['opt_out']
        amount_usd = d['amount_cents'] / 100.0

        options = []
        for channel, cost in COST_USD.items():
            row = con.execute(
                """SELECT COUNT(*) AS n,
                          SUM(CASE WHEN outcome = 'paid' THEN 1 ELSE 0 END) AS paid
                   FROM attempts WHERE debtor_id = ? AND channel = ?""",
                (debtor_id, channel),
            ).fetchone()
            n, paid = row['n'], row['paid'] or 0
            p_pago = (paid / n) if n else 0.0
            valor = round(amount_usd * p_pago - cost, 4)
            options.append({'channel': channel, 'p_pago': round(p_pago, 4),
                             'cost_usd': cost, 'valor_usd': valor})

        blocked = bool(opt_out) or not bool(consent)
        reason = 'opt_out' if opt_out else ('no_consent' if not consent else None)

        entry = {
            'debtor_id': debtor_id,
            'debtor_name': name,
            'invoice_id': d['invoice_id'],
            'invoice_amount_usd': amount_usd,
            'options': options,
            'blocked': blocked,
            'block_reason': reason,
        }

        if not blocked:
            chosen = max(options, key=lambda o: o['valor_usd'])
            voz = next(o for o in options if o['channel'] == 'voz')
            downgraded_from = 'voz' if (voz['valor_usd'] < 0 and chosen['channel'] != 'voz') else None
            entry['chosen'] = chosen['channel']
            entry['downgraded_from'] = downgraded_from
        else:
            entry['chosen'] = None
            entry['downgraded_from'] = None

        plan.append(entry)

    return plan


# --------------------------------------------------------------------------
# NVIDIA Nemotron — one-sentence Spanish reasoning (numbers already fixed)
# --------------------------------------------------------------------------

_THINK_RE = re.compile(r'<think>.*?</think>', re.IGNORECASE | re.DOTALL)


def _get_nvidia_key() -> str | None:
    # 1. /opt/settle/.env (autoritativa).
    try:
        m = re.search(r'^NVIDIA_API_KEY=(nvapi-[A-Za-z0-9_-]+)\s*$', ENV_PATH.read_text(), re.MULTILINE)
        if m: return m.group(1).strip()
    except Exception:
        pass
    # 2. Fallback: /root/.hermes/.env directo (no grep -r, muy lento por backups).
    try:
        h_env = HERMES_PATH / '.env'
        if h_env.exists():
            m = re.search(r'^NVIDIA_API_KEY=(nvapi-[A-Za-z0-9_-]+)\s*$', h_env.read_text(), re.MULTILINE)
            if m: return m.group(1).strip()
    except Exception:
        pass
    return None


def nemotron_reason(user_prompt: str, fallback: str) -> dict:
    """Return {'text': str, 'status': int|str|None, 'used_fallback': bool}.
    Never raises. Never leaks the API key."""
    api_key = _get_nvidia_key()
    if not api_key:
        return {'text': fallback, 'status': 'no_api_key', 'used_fallback': True}

    body = json.dumps({
        'model': NEMOTRON_MODEL,
        'messages': [
            {'role': 'system', 'content': (
                'Eres el motor de decisiones de un sistema de cobranza. '
                'Responde UNICAMENTE con una sola oracion en espanol, directa y concreta, '
                'sin explicar tu razonamiento interno, sin etiquetas <think>, sin comillas, '
                'sin markdown.'
            )},
            {'role': 'user', 'content': user_prompt},
        ],
        'max_tokens': 150,
        'temperature': 0.3,
    }).encode('utf-8')

    req = urllib.request.Request(
        NEMOTRON_URL, data=body, method='POST',
        headers={
            'Authorization': f'Bearer {api_key}',
            'Content-Type': 'application/json',
        },
    )

    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=NEMOTRON_TIMEOUT_SEC) as resp:
            status = resp.status
            payload = json.loads(resp.read().decode('utf-8'))
        elapsed = time.time() - t0
        content = payload['choices'][0]['message']['content']
        content = _THINK_RE.sub('', content).strip().strip('"').strip()
        # collapse to first non-empty line/sentence, just in case
        content = ' '.join(content.split())
        if not content:
            return {'text': fallback, 'status': status, 'used_fallback': True, 'elapsed_sec': round(elapsed, 2)}
        return {'text': content, 'status': status, 'used_fallback': False, 'elapsed_sec': round(elapsed, 2)}
    except urllib.error.HTTPError as e:
        return {'text': fallback, 'status': e.code, 'used_fallback': True, 'elapsed_sec': round(time.time() - t0, 2)}
    except Exception as e:
        return {'text': fallback, 'status': f'ERROR:{type(e).__name__}', 'used_fallback': True,
                'elapsed_sec': round(time.time() - t0, 2)}


# --------------------------------------------------------------------------
# Sidecar event emission
# --------------------------------------------------------------------------

def get_event_token() -> str:
    txt = ENV_PATH.read_text()
    m = re.search(r'^SETTLE_EVENT_TOKEN=(.+)$', txt, re.MULTILINE)
    if not m:
        raise RuntimeError('SETTLE_EVENT_TOKEN not found in /opt/settle/.env')
    return m.group(1).strip()


def post_event(token: str, event: dict) -> dict:
    body = json.dumps(event).encode('utf-8')
    req = urllib.request.Request(
        SIDECAR_EVENT_URL, data=body, method='POST',
        headers={'Content-Type': 'application/json', 'X-Settle-Token': token},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return {'status': resp.status, 'body': resp.read().decode('utf-8')}
    except urllib.error.HTTPError as e:
        return {'status': e.code, 'body': e.read().decode('utf-8')}
    except Exception as e:
        return {'status': f'ERROR:{type(e).__name__}', 'body': str(e)}


# --------------------------------------------------------------------------
# Presentation
# --------------------------------------------------------------------------

def print_plan_table(plan: list[dict], reasoning_by_debtor: dict[str, str]) -> None:
    print('\n' + '=' * 88)
    print('SETTLE — DECISION ENGINE PLAN (unit economics computed in Python, live)')
    print('=' * 88)
    for entry in plan:
        print(f"\n[{entry['debtor_id']}] {entry['debtor_name']}  "
              f"(factura {entry['invoice_id']}, ${entry['invoice_amount_usd']:.2f} USD)")
        for o in entry['options']:
            marker = ' <== CHOSEN' if (entry.get('chosen') == o['channel']) else ''
            print(f"    {o['channel']:<6} P_pago={o['p_pago']:.4f}  "
                  f"cost=${o['cost_usd']:.3f}  valor=${o['valor_usd']:+.4f}{marker}")
        if entry['blocked']:
            print(f"    >>> BLOCKED (guardrail: {entry['block_reason']}) — no contact will be made")
        else:
            dg = f" (downgraded_from={entry['downgraded_from']})" if entry['downgraded_from'] else ''
            print(f"    >>> CHOSEN: {entry['chosen']}{dg}")
        reasoning = reasoning_by_debtor.get(entry['debtor_id'])
        if reasoning:
            print(f"    Nemotron: \"{reasoning}\"")
    print('\n' + '=' * 88 + '\n')


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def main() -> int:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row

    seeded = seed_if_needed(con)
    print(f"[seed] {'inserted DBT-SOL / INV-0125 / 150 attempts' if seeded else 'DBT-SOL already present, skipped (idempotent)'}")

    plan = compute_plan(con)
    con.close()

    by_id = {e['debtor_id']: e for e in plan}
    decision_entry = by_id.get(SPOTLIGHT_DECISION_DEBTOR)
    guardrail_entry = by_id.get(SPOTLIGHT_GUARDRAIL_DEBTOR)

    reasoning_by_debtor: dict[str, str] = {}
    nemotron_calls: list[dict] = []

    # --- spotlight 1: DBT-SOL decision ---
    if decision_entry:
        opts_desc = ', '.join(
            f"{o['channel']}: P_pago={o['p_pago']:.2f}, costo=${o['cost_usd']:.3f}, valor=${o['valor_usd']:+.3f}"
            for o in decision_entry['options']
        )
        fallback = (
            f"Se eligio el canal {decision_entry['chosen']} para {decision_entry['debtor_name']} "
            f"porque maximiza el valor esperado frente a voz, cuyo valor esperado es negativo "
            f"dado su bajo P_pago historico."
        )
        user_prompt = (
            f"Deudor '{decision_entry['debtor_name']}' tiene una factura de "
            f"${decision_entry['invoice_amount_usd']:.2f} USD vencida. Valores esperados por canal: "
            f"{opts_desc}. El sistema decidio usar '{decision_entry['chosen']}' "
            f"(downgrade desde voz porque voz da perdida). "
            f"En una sola oracion en espanol, justifica esta decision para un dashboard en vivo."
        )
        result = nemotron_reason(user_prompt, fallback)
        nemotron_calls.append({'label': 'decision:DBT-SOL', **result})
        reasoning_by_debtor[SPOTLIGHT_DECISION_DEBTOR] = result['text']

    # --- spotlight 2: DBT-X guardrail ---
    if guardrail_entry:
        fallback = (
            f"El sistema bloquea todo contacto hacia {guardrail_entry['debtor_name']} "
            f"porque solicito explicitamente no ser contactado (opt_out), y esa preferencia "
            f"tiene prioridad absoluta sobre cualquier calculo de valor esperado."
        )
        user_prompt = (
            f"El deudor '{guardrail_entry['debtor_name']}' marco opt_out=1 (pidio no ser contactado mas). "
            f"El sistema bloquea cualquier intento de cobranza hacia el sin excepcion. "
            f"En una sola oracion en espanol, explica esta decision de guardrail para un dashboard en vivo."
        )
        result = nemotron_reason(user_prompt, fallback)
        nemotron_calls.append({'label': 'guardrail:DBT-X', **result})
        reasoning_by_debtor[SPOTLIGHT_GUARDRAIL_DEBTOR] = result['text']

    print_plan_table(plan, reasoning_by_debtor)

    any_200 = any(c.get('status') == 200 for c in nemotron_calls)
    print('[nemotron] calls:')
    for c in nemotron_calls:
        print(f"    {c['label']}: status={c['status']} used_fallback={c['used_fallback']} "
              f"elapsed={c.get('elapsed_sec', '?')}s")
    print(f"[nemotron] at least one HTTP 200: {any_200}")

    # --- emit events ---
    token = get_event_token()
    emitted = []

    if decision_entry:
        decision_event = {
            'type': 'decision',
            'debtor_name': decision_entry['debtor_name'],
            'invoice_amount_usd': decision_entry['invoice_amount_usd'],
            'options': decision_entry['options'],
            'chosen': decision_entry['chosen'],
            'downgraded_from': decision_entry['downgraded_from'],
            'reasoning': reasoning_by_debtor.get(SPOTLIGHT_DECISION_DEBTOR, ''),
        }
        resp = post_event(token, decision_event)
        emitted.append(('decision', decision_event, resp))

    if guardrail_entry:
        guardrail_event = {
            'type': 'guardrail',
            'debtor_name': guardrail_entry['debtor_name'],
            'blocked': True,
            'reason': guardrail_entry['block_reason'] or 'opt_out',
            'message': reasoning_by_debtor.get(SPOTLIGHT_GUARDRAIL_DEBTOR, ''),
        }
        resp = post_event(token, guardrail_event)
        emitted.append(('guardrail', guardrail_event, resp))

    print('\n[emit] events posted to sidecar /event:')
    for kind, evt, resp in emitted:
        print(f"  -- {kind} --")
        print(f"     {json.dumps(evt, ensure_ascii=False)}")
        print(f"     sidecar response: {resp}")

    return 0


if __name__ == '__main__':
    sys.exit(main())
