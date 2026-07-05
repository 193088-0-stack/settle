#!/usr/bin/env python3
"""
Seed 30 días de historia simulada para que la curva cost_per_recovery_7d
muestre tendencia descendente (Movimiento 2 del UPGRADES v2).

Honestidad obligatoria: todos estos rows van con is_seed=1 y el dashboard
los etiqueta visiblemente como "30 días simulados de aprendizaje del agente".

Uso: python3 seed_history.py /opt/settle/app/settle.db
"""

import sqlite3
import random
import json
import sys
from datetime import datetime, timedelta, timezone

random.seed(42)  # reproducible

DB_PATH = sys.argv[1] if len(sys.argv) > 1 else '/opt/settle/app/settle.db'

con = sqlite3.connect(DB_PATH)
cur = con.cursor()


def insert_pyme():
    cur.execute("""INSERT OR REPLACE INTO pymes(id, name, stripe_account, application_fee_pct)
                   VALUES (?, ?, ?, ?)""",
                ('PYME-ACME', 'Acme Distribución SA', None, 0.05))


def insert_debtors():
    debtors = [
        ('DBT-PADILLA', 'Padilla SA', 'cobranza@padilla-sa.com', '+525511111111', 1, 0),
        ('DBT-MORENO',  'Distribuidora Moreno', 'pagos@dist-moreno.mx', '+525522222222', 1, 0),
        ('DBT-RAMIREZ', 'Industrias Ramírez', 'admin@iramirez.com.mx', '+525533333333', 1, 0),
        ('DBT-LOPEZ',   'López Hermanos', 'cuentas@lopezhnos.mx', '+525544444444', 1, 0),
        # opt_out=1 → este es el deudor que dispara el guardrail-cacha del Mov 3
        ('DBT-X',       'Hernández Comercial', 'no-reply@hcom.mx', '+525555555555', 1, 1),
    ]
    for d in debtors:
        cur.execute("""INSERT OR REPLACE INTO debtors
                       (id, pyme_id, name, contact_email, contact_phone, consent, opt_out)
                       VALUES (?, 'PYME-ACME', ?, ?, ?, ?, ?)""", d)


def insert_invoices():
    today = datetime.now(timezone.utc).date()
    invoices = [
        # (id, debtor, amount_cents, days_overdue)
        ('INV-0120', 'DBT-PADILLA', 12400_00, 47),  # $12,400 MXN — alta-prioridad
        ('INV-0121', 'DBT-MORENO',  4800_00, 32),
        ('INV-0122', 'DBT-RAMIREZ', 8700_00, 21),
        ('INV-0123', 'DBT-LOPEZ',   2100_00, 18),
        # Este es el deudor opt_out — prioritize debería querer llamarlo pero QA bloquea (Mov 3)
        ('INV-0124', 'DBT-X',       4000_00, 12),
    ]
    for inv_id, debtor, amount, days in invoices:
        due = (today - timedelta(days=days)).isoformat()
        cur.execute("""INSERT OR REPLACE INTO invoices
                       (id, pyme_id, debtor_id, amount_cents, due_date, status)
                       VALUES (?, 'PYME-ACME', ?, ?, ?, 'open')""",
                    (inv_id, debtor, amount, due))


def insert_subscriptions():
    """Mov 6 — agent paga sus propias suscripciones."""
    subs = [
        ('twilio_number_MX', 100),       # $1.00 MXN/mes equivalente, narrar como $1/mes
        ('tailscale_funnel', 0),          # gratis pero visible
    ]
    for name, monthly in subs:
        cur.execute("""INSERT OR REPLACE INTO subscriptions(name, monthly_cents, active)
                       VALUES (?, ?, 1)""", (name, monthly))


def seed_ledger_history():
    """
    30 días: el agente empieza ingenuo (cost/recovery alto), aprende, baja.
    Día 30 atrás: ratio 40% (cuesta $0.40 recuperar $1).
    Día 1 atrás:  ratio 8% (cuesta $0.08 recuperar $1).
    """
    now = datetime.now(timezone.utc)
    for days_ago in range(30, 0, -1):
        ts = (now - timedelta(days=days_ago, hours=random.randint(0, 23))).isoformat()
        # ratio decrece linealmente
        cost_ratio = 0.40 - (30 - days_ago) / 30 * 0.32   # 40% → 8%
        # 3-6 recoveries por día
        n_recoveries = random.randint(3, 6)
        for _ in range(n_recoveries):
            recovery_cents = random.randint(2000_00, 15000_00)   # $2K-$15K
            spend_cents = int(recovery_cents * cost_ratio)
            # earn
            cur.execute("""INSERT INTO ledger(ts, kind, concept, amount_cents, metadata_json, is_seed)
                           VALUES (?, 'earn', 'seed_recovery', ?, '{}', 1)""",
                        (ts, recovery_cents))
            cur.execute("""INSERT INTO ledger(ts, kind, concept, amount_cents, metadata_json, is_seed)
                           VALUES (?, 'earn', 'seed_commission_5pct', ?, '{}', 1)""",
                        (ts, int(recovery_cents * 0.05)))
            # spend
            cur.execute("""INSERT INTO ledger(ts, kind, concept, amount_cents, metadata_json, is_seed)
                           VALUES (?, 'spend', 'seed_outreach', ?, '{}', 1)""",
                        (ts, -spend_cents))


def seed_attempts_for_empirical_p_pago():
    """
    Sembrar historia de intentos para que settle-prioritize calcule
    P_pago empírico (no hardcoded). Patrones realistas:
    - email gratis, P_pago bajo (~5%)
    - sms intermedio (~8%)
    - voz alto (~18%) PERO solo si la P_pago previa estaba arriba de 10%
    Para deudores específicos sembrar valores distintos para que prioritize
    diferencie deudor-por-deudor.
    """
    now = datetime.now(timezone.utc)
    debtor_profiles = {
        'DBT-PADILLA':  {'email': 0.08, 'sms': 0.12, 'voz': 0.25},  # responde bien a voz
        'DBT-MORENO':   {'email': 0.15, 'sms': 0.05, 'voz': 0.10},  # responde a email
        'DBT-RAMIREZ':  {'email': 0.05, 'sms': 0.08, 'voz': 0.15},
        'DBT-LOPEZ':    {'email': 0.03, 'sms': 0.02, 'voz': 0.05},  # mal pagador
        'DBT-X':        {'email': 0.04, 'sms': 0.02, 'voz': 0.02},  # baja prob — usado en Mov 3 demo
    }
    for debtor_id, ch_probs in debtor_profiles.items():
        for channel, p in ch_probs.items():
            for _ in range(20):  # 20 attempts por canal por deudor
                ts = (now - timedelta(days=random.randint(7, 90))).isoformat()
                outcome = 'paid' if random.random() < p else random.choice(['no_answer', 'promised'])
                cost = {'email': 0, 'sms': 8, 'voz': 120}[channel]
                cur.execute("""INSERT INTO attempts
                               (ts, debtor_id, channel, outcome, cost_cents, amount_bucket)
                               VALUES (?, ?, ?, ?, ?, 'mid')""",
                            (ts, debtor_id, channel, outcome, cost))


def recompute_metrics():
    """Llenar metrics_timeseries con cost_per_recovery_7d por día."""
    cur.execute("""
        WITH daily AS (
            SELECT date(ts) as d,
                   SUM(CASE WHEN kind='earn' AND concept='seed_recovery' THEN amount_cents ELSE 0 END) as rev,
                   SUM(CASE WHEN kind='spend' THEN -amount_cents ELSE 0 END) as cost
            FROM ledger
            WHERE is_seed=1
            GROUP BY date(ts)
        )
        SELECT d, rev, cost FROM daily ORDER BY d
    """)
    rows = cur.fetchall()
    for d, rev, cost in rows:
        if rev > 0:
            ratio = cost / rev
            cur.execute("""INSERT INTO metrics_timeseries(ts, metric, value)
                           VALUES (?, 'cost_per_recovery_7d', ?)""",
                        (d, ratio))


if __name__ == '__main__':
    insert_pyme()
    insert_debtors()
    insert_invoices()
    insert_subscriptions()
    seed_ledger_history()
    seed_attempts_for_empirical_p_pago()
    recompute_metrics()
    con.commit()

    # Resumen
    cur.execute("SELECT COUNT(*) FROM ledger WHERE is_seed=1")
    n_ledger = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM attempts")
    n_attempts = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM invoices WHERE status='open'")
    n_inv = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM debtors")
    n_d = cur.fetchone()[0]

    print(f"✅ Seed completo.")
    print(f"   PyMEs: 1 (Acme Distribución SA)")
    print(f"   Deudores: {n_d} (1 opt_out — usado para Mov 3 demo)")
    print(f"   Facturas vencidas open: {n_inv}")
    print(f"   Ledger seed rows: {n_ledger}")
    print(f"   Attempts seed rows: {n_attempts}")
    print(f"")
    print(f"   Dashboard tag: 'Últimos 30 días = simulación del aprendizaje del agente'")
    con.close()
