"""app/paypal_view.py — read-only snapshot of the PayPal rail for the dashboard (GET /api/paypal).

One row per invoice: its PayPal state (paid | sent | draft | open) and the latest decision Settle recorded for it
(rails.decide.record writes one 'decision' ledger row per invoice and run). Nothing here writes. Stdlib only."""
from __future__ import annotations

import json
import sqlite3


def _json(raw) -> dict:
    try:
        v = json.loads(raw or "{}")
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}


def snapshot(con: sqlite3.Connection) -> dict:
    latest = {}   # invoice id -> its last decision (ledger rows come in order)
    for (raw,) in con.execute("SELECT metadata_json FROM ledger WHERE kind = 'decision' AND is_seed = 0 ORDER BY id"):
        d = _json(raw)
        if d.get("invoice_id"):
            latest[d["invoice_id"]] = d
    rows, avoided = [], 0.0
    for inv_id, debtor, amount, status, raw in con.execute(
            "SELECT i.id, COALESCE(d.name, i.debtor_id), i.amount_cents, i.status, i.metadata_json"
            " FROM invoices i LEFT JOIN debtors d ON d.id = i.debtor_id ORDER BY i.id"):
        meta, d = _json(raw), latest.get(inv_id)
        state = ("paid" if status == "paid" else "sent" if meta.get("paypal_sent")
                 else "draft" if meta.get("paypal_invoice_id") else "open")
        row = {"invoice_id": inv_id, "debtor": debtor, "amount_usd": amount / 100, "state": state,
               "paypal_invoice_id": meta.get("paypal_invoice_id"), "decision": None, "loss_avoided_usd": 0.0}
        if d:
            chosen = next((o for o in d.get("options", []) if o.get("action") == d.get("action")), {})
            lost = sum(r.get("expected_loss_cents", 0) for r in d.get("refused", [])) / 100
            row["decision"] = {"action": d.get("action"), "reason": d.get("reason"), "p_pay": chosen.get("p_pay"),
                               "ev_usd": None if d.get("ev_cents") is None else d["ev_cents"] / 100}
            row["loss_avoided_usd"] = lost
            avoided += lost
        rows.append(row)
    paid = con.execute("SELECT COALESCE(SUM(amount_cents), 0) FROM ledger WHERE kind = 'earn' AND is_seed = 0"
                       " AND json_extract(metadata_json, '$.rail') = 'paypal'").fetchone()[0]
    return {"invoices": rows, "paid_usd": paid / 100, "loss_avoided_usd": avoided}
