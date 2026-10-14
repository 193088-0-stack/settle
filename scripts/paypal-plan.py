#!/usr/bin/env python3
"""paypal-plan.py — print Settle's PayPal decision plan; optionally carry it out in the PayPal sandbox.

    python3 scripts/paypal-plan.py --demo                    # in-memory demo data (labeled), plan only, no network
    python3 scripts/paypal-plan.py --db app/settle.db        # plan for a real Settle DB, no network
    python3 scripts/paypal-plan.py --db app/settle.db --execute --budget-cents 240
        # sandbox only; needs PAYPAL_CLIENT_ID / PAYPAL_CLIENT_SECRET in the environment or in
        # /etc/omen/agentes/paypal-sandbox.env. Without them it refuses before any call.
        # It first books what PayPal already reports as paid (paypal-sync), then plans, then acts; before a reminder,
        # an sms or a call it reads the invoice again and stops if PayPal no longer awaits payment. An sms or call is
        # handed off with its attempt_id; the skill confirms it with scripts/paypal-handoff.py.

The numbers come from rails/decide.py (deterministic). The note PayPal prints on a new invoice is drafted by
Claude Haiku (rails/note.py) when ANTHROPIC_API_KEY is in the environment or in /etc/omen/agentes/anthropic.env,
and only if it passes the deterministic gate; otherwise a fixed template goes. The model never picks a number.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rails.decide import execute, plan, record, resolve_attempts  # noqa: E402
from rails.paypal import Blocked, PayPalRail, RailError, sync_paid  # noqa: E402
from rails.note import Claude, note_for_decision  # noqa: E402
from rails.env import PAYPAL_ENV as ENV_FILE, anthropic_key, paypal_credentials as credentials  # noqa: E402


def demo_db(now: datetime) -> sqlite3.Connection:
    """Labeled demo data: one business, five debtors, attempt history. Not third parties; nothing is real money."""
    con = sqlite3.connect(":memory:", isolation_level=None)
    con.executescript((ROOT / "app" / "schema.sql").read_text())
    con.execute("INSERT INTO pymes (id, name) VALUES ('PYME-ACME', 'Acme Distribución (demo)')")
    debtors = [("DBT-PADILLA", "Padilla SA", 1, 0, "+5255****1111"), ("DBT-SOL", "Abarrotes El Sol", 1, 0, "+5255****2222"),
               ("DBT-MORENO", "Distribuidora Moreno", 1, 0, None), ("DBT-X", "Hernández Comercial", 1, 1, "+5255****5555"),
               ("DBT-NUEVO", "Ferretería Nueva", 1, 0, "+5255****6666")]
    for did, name, consent, opt_out, phone in debtors:
        con.execute("INSERT INTO debtors (id, pyme_id, name, contact_email, contact_phone, consent, opt_out)"
                    " VALUES (?, 'PYME-ACME', ?, ?, ?, ?, ?)", (did, name, f"pagos@{did.lower()}.example", phone,
                                                                  consent, opt_out))
    sent = json.dumps({"paypal_invoice_id": "INV2-DEMO-0000-0000-0000", "paypal_sent": True})
    invoices = [("INV-0120", "DBT-PADILLA", 48000, sent), ("INV-0125", "DBT-SOL", 4000, sent),
                ("INV-0121", "DBT-MORENO", 12000, sent), ("INV-0124", "DBT-X", 40000, sent),
                ("INV-0130", "DBT-NUEVO", 21000, "{}")]
    for iid, did, cents, meta in invoices:
        con.execute("INSERT INTO invoices (id, pyme_id, debtor_id, amount_cents, due_date, metadata_json)"
                    " VALUES (?, 'PYME-ACME', ?, ?, ?, ?)", (iid, did, cents, (now - timedelta(days=40)).date().isoformat(), meta))
    old = (now - timedelta(days=60)).isoformat()
    history = {"DBT-PADILLA": {"voz": (20, 5), "email": (20, 1)}, "DBT-SOL": {"voz": (50, 1), "sms": (50, 1), "email": (50, 2)},
               "DBT-MORENO": {"email": (20, 3)}, "DBT-X": {"voz": (20, 4)}}
    for did, chans in history.items():
        for ch, (n, paid) in chans.items():
            for i in range(n):
                con.execute("INSERT INTO attempts (ts, debtor_id, channel, outcome, cost_cents, metadata_json)"
                            " VALUES (?, ?, ?, ?, 0, '{\"seed\": true}')", (old, did, ch, "paid" if i < paid else "no_answer"))
    return con


def usd(c) -> str:
    return "—" if c is None else ("-" if c < 0 else "") + f"${abs(c) / 100:,.2f}"


def show(decisions: list[dict], budget: int, demo: bool) -> None:
    print(f"SETTLE x PAYPAL — decision plan (EV = P_pay x (due - PayPal fee) - cost; budget {usd(budget)})")
    if demo:
        print("DEMO DATA: seeded business, debtors and attempt history (labeled; nothing here is a real payment)")
    avoided = 0.0
    for d in decisions:
        print(f"\n[{d['invoice_id']}] {d['debtor_name']}  due {usd(d['due_cents'])}  PayPal fee {usd(d['fee_cents'])}")
        for o in d["options"]:
            p = "no data" if o["p_pay"] is None else f"P={o['p_pay']:.2f}"
            mark = "  <== CHOSEN" if o["action"] == d["action"] else (f"  ({o['why']})" if o["why"] else "")
            print(f"    {o['action']:<14} {p:<8} n={o['n']:<3} cost {usd(o['cost_cents']):>6}  EV {usd(o['ev_cents']):>9}{mark}")
        for r in d["refused"]:
            avoided += r["expected_loss_cents"]
            print(f"    refused {r['action']}: expected loss {usd(r['expected_loss_cents'])} not taken")
        print(f"    >>> {d['action'].upper()}: {d['reason']}")
    print(f"\nexpected loss avoided this run: {usd(avoided)}")


def main(argv=None, rail_factory=PayPalRail) -> int:
    ap = argparse.ArgumentParser()
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--demo", action="store_true")
    src.add_argument("--db")
    ap.add_argument("--budget-cents", type=int, default=0)
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    rail = None
    if a.execute:                                   # refuse before reading anything or calling anyone
        if a.demo:
            print("refused: --execute needs a real Settle DB, not demo data", file=sys.stderr)
            return 2
        creds = credentials()
        if creds is None:
            print(f"refused: no sandbox credentials (env or {ENV_FILE}); nothing was sent", file=sys.stderr)
            return 2
        rail = rail_factory(*creds)
    con = demo_db(now) if a.demo else sqlite3.connect(a.db, isolation_level=None)
    if rail is not None:   # book what PayPal already has before planning (Ayanami's review of 6a3acd0, fix a)
        synced = sync_paid(rail, con)
        print(json.dumps({"sync_before_plan": {"invoices_read": len(synced),
                                               "booked_cents": sum(r["delta_cents"] for r in synced),
                                               "errors": sum(r["status"] == "error" for r in synced)},
                          "attempts_resolved": resolve_attempts(con, now)}, sort_keys=True))
    decisions = plan(con, now, budget_cents=a.budget_cents)
    if a.json:
        print(json.dumps(decisions, indent=1, sort_keys=True))
    else:
        show(decisions, a.budget_cents, a.demo)
    if rail is None:
        return 0
    key = anthropic_key()
    claude = Claude(key) if key else None
    print(f"note: {'Claude Haiku behind the gate' if claude else 'fixed template (no ANTHROPIC_API_KEY)'}")
    record(con, decisions, now)
    for d in decisions:
        try:
            n = note_for_decision(con, d, claude, now) if d["action"] in ("paypal_send", "paypal_remind") else None
            out = execute(rail, con, d, n["text"] if n else "", now)
            if n:
                out["note"] = {"source": n["source"], "why": n["why"]}
            print(d["invoice_id"], out)
            if out.get("status") == "handoff":   # credited only once the skill confirms it (rails/decide.py)
                print(f"    confirm: python3 scripts/paypal-handoff.py --db {a.db} --attempt {out['attempt_id']}"
                      " --done | --not-done")
        except (Blocked, RailError) as e:
            print(d["invoice_id"], {"status": "stopped", "why": str(e)})
    return 0


if __name__ == "__main__":
    sys.exit(main())
