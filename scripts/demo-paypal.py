#!/usr/bin/env python3
"""demo-paypal.py — the whole PayPal flow of Settle in one run, with no PayPal account.

    python3 scripts/demo-paypal.py                 # fake sandbox (rails/fake_paypal.py, the one the tests use); no network
    python3 scripts/demo-paypal.py --sandbox       # real PayPal sandbox; exit 2 without credentials (rails/env.py)
    python3 scripts/demo-paypal.py --sandbox --ai  # same, and the note is drafted by Claude (needs an Anthropic key)

Fake mode: seed a temporary SQLite DB (scripts/seed_history.py) -> plan with EV and the budget knapsack (the first
touches, 8 days ago on a simulated clock) -> create_draft with the note (the fixed template, never a model call)
-> send -> plan again today: reminder, sms or voice per invoice, and the expected loss avoided on what it refuses
-> a webhook INVOICING.INVOICE.PAID (a signature PayPal does not verify is rejected, a verified one books once, a
replay books 0) -> the sync re-reads the invoices still open and books nothing more. What is fake: PayPal's answers
(rails/fake_paypal.py). What is real: the rest of Settle's code (rails/, SQLite).
Sandbox mode runs the first touches only (PayPal's clock cannot be moved, and a sandbox buyer has to pay the invoice
by hand); then run scripts/paypal-sync.py on the DB it prints. The note is the fixed template unless --ai is given.
Before any POST it refuses (exit 2) if a debtor to touch has an email outside @example.com. Not yet run against a live sandbox account.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rails.decide import execute, plan, record, resolve_attempts  # noqa: E402
from rails.env import PAYPAL_ENV, anthropic_key, paypal_credentials  # noqa: E402
from rails.fake_paypal import FakeSandbox  # noqa: E402
from rails.note import Claude, note_for_decision  # noqa: E402
from rails.paypal import Blocked, PayPalRail, RailError, handle_webhook, sync_paid  # noqa: E402

SIG = {"PAYPAL-AUTH-ALGO": "SHA256withRSA", "PAYPAL-CERT-URL": "https://api.sandbox.paypal.com/v1/notifications/certs/CERT-1",
       "PAYPAL-TRANSMISSION-ID": "t-1", "PAYPAL-TRANSMISSION-SIG": "c2ln", "PAYPAL-TRANSMISSION-TIME": "2026-10-14T13:00:00Z"}
BUDGET = 240   # cents spent on sms/voice per run, as in docs/PAYPAL-RAIL.md


def _usd():
    spec = importlib.util.spec_from_file_location("paypal_plan_cli", ROOT / "scripts" / "paypal-plan.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.usd


def use_reserved_emails(con: sqlite3.Connection) -> None:
    """The seed's debtor emails are invented but look real: PayPal must only ever be asked to invoice @example.com."""
    con.execute("UPDATE debtors SET contact_email = lower(id) || '@example.com'")


def not_reserved(con: sqlite3.Connection, decisions: list[dict]) -> list[str]:
    """Debtors the plan would send a PayPal invoice to whose email is not on the reserved domain."""
    return [row[0] for d in decisions if d["action"] == "paypal_send" for row in con.execute(
        "SELECT id FROM debtors WHERE id = ? AND COALESCE(contact_email, '') NOT LIKE '%@example.com'", (d["debtor_id"],))]


def booked(con: sqlite3.Connection) -> int:
    return con.execute("SELECT COALESCE(SUM(amount_cents), 0) FROM ledger WHERE kind = 'earn' AND is_seed = 0").fetchone()[0]


def step(n: int, text: str) -> None:
    print(f"\n[{n}] {text}")


def main(argv=None, rail_factory=PayPalRail) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sandbox", action="store_true", help="use the real PayPal sandbox instead of the fake")
    ap.add_argument("--ai", action="store_true", help="with --sandbox: draft the note with Claude (needs an Anthropic key)")
    ap.add_argument("--db", help="where to write the SQLite DB (default: a new temp directory); must not exist")
    a = ap.parse_args(argv)
    fake = None
    if a.ai and not a.sandbox:
        print("refused: --ai only applies with --sandbox (the fake never calls a model)", file=sys.stderr)
        return 2
    if a.sandbox:
        creds = paypal_credentials()
        if creds is None:
            print(f"refused: --sandbox needs PAYPAL_CLIENT_ID and PAYPAL_CLIENT_SECRET (environment or {PAYPAL_ENV}); "
                  "nothing was sent. Run without --sandbox to use the fake.", file=sys.stderr)
            return 2
        key = anthropic_key() if a.ai else None
        if a.ai and not key:
            print("refused: --ai needs an Anthropic key (environment or /etc/omen/agentes/anthropic.env); nothing was sent.",
                  file=sys.stderr)
            return 2
        rail = rail_factory(*creds)
        claude = Claude(key) if key else None
    else:
        fake = FakeSandbox()
        rail, claude = PayPalRail("demo-id", "demo-key", transport=fake), None   # the fake mode never calls a model
    path = Path(a.db) if a.db else Path(tempfile.mkdtemp(prefix="settle-demo-")) / "settle.db"
    if path.exists():
        print(f"refused: {path} already exists", file=sys.stderr)
        return 2
    usd = _usd()
    now = datetime.now(timezone.utc)
    then = now - timedelta(days=8) if fake else now   # the fake mode plays the first touches 8 days ago

    print("SETTLE x PAYPAL INVOICING v2 — demo " + ("(FAKE sandbox: no network, no PayPal account)" if fake else "(REAL PayPal sandbox)"))
    step(0, "seed a temporary DB")
    con = sqlite3.connect(path, isolation_level=None)
    con.executescript((ROOT / "app" / "schema.sql").read_text())
    seed = subprocess.run([sys.executable, str(ROOT / "scripts" / "seed_history.py"), str(path)], capture_output=True, text=True)
    if seed.returncode:
        print("seed failed:", seed.stderr.strip()[-300:], file=sys.stderr)
        return 1
    use_reserved_emails(con)
    n_inv, n_att = (con.execute(q).fetchone()[0] for q in ("SELECT COUNT(*) FROM invoices", "SELECT COUNT(*) FROM attempts"))
    print(f"    {path}: {n_inv} overdue invoices, {n_att} simulated past attempts (seed_history.py); debtor emails set to @example.com")

    step(1, f"plan, first touches{' (simulated clock: 8 days ago)' if fake else ''}: EV = P_pay x (due - PayPal fee) - cost")
    decisions = plan(con, then, budget_cents=0)
    for d in decisions:
        ev = next((o["ev_cents"] for o in d["options"] if o["action"] == d["action"]), None)
        print(f"    {d['invoice_id']}  {d['debtor_name']:<22} due {usd(d['due_cents']):>10}  fee {usd(d['fee_cents']):>7}"
              f"  -> {d['action']:<12} {'EV ' + usd(ev) if ev is not None else d['reason']}")
    bad = not_reserved(con, decisions)
    if bad:   # before any POST: the only barrier between the seed's addresses and a PayPal invoice
        print(f"refused: debtors {bad} have an email outside @example.com; nothing was sent", file=sys.stderr)
        return 2
    record(con, decisions, then)

    step(2, "act: note passes the QA gate -> create_draft -> send (due on receipt, Settle id in detail.reference)")
    for d in decisions:
        if d["action"] != "paypal_send":
            continue
        try:
            n = note_for_decision(con, d, claude, then)
            out = execute(rail, con, d, n["text"], then)
            print(f"    {d['invoice_id']}  {d['debtor_name']:<22} note: {n['source']:<8} -> {out['paypal_invoice_id']} sent")
        except (Blocked, RailError) as e:
            print(f"    {d['invoice_id']}  stopped: {e}")
    print("    " + "; ".join(f"{d['invoice_id']} {d['action']} ({d['reason']})" for d in decisions if d["action"] == "blocked"))

    delta = errors = 0
    if fake:
        step(3, "plan today (+8 days): reminder (free), sms ($0.08) or voice ($1.20); budget " + usd(BUDGET))
        decisions = plan(con, now, budget_cents=BUDGET)
        avoided = 0.0
        for d in decisions:
            print(f"    {d['invoice_id']}  {d['debtor_name']:<22} due {usd(d['due_cents']):>10}  -> {d['action'].upper()}: {d['reason']}")
            for o in d["options"]:
                p = "no data" if o["p_pay"] is None else f"P={o['p_pay']:.2f}"
                print(f"        {o['action']:<14} {p:<8} cost {usd(o['cost_cents']):>6}  EV {usd(o['ev_cents']):>9}"
                      f"{'  <== chosen' if o['action'] == d['action'] else ('  (' + o['why'] + ')' if o['why'] else '')}")
            for r in d["refused"]:
                avoided += r["expected_loss_cents"]
                print(f"        refused {r['action']}: expected loss {usd(r['expected_loss_cents'])} not taken")
        print(f"    expected loss avoided: {usd(avoided)}")
        record(con, decisions, now)
        for d in decisions:
            if d["action"] == "paypal_remind":
                n = note_for_decision(con, d, None, now)
                print(f"    {d['invoice_id']}  remind -> {execute(rail, con, d, n['text'], now)['status']}")
            elif d["action"] in ("sms", "voz"):
                print(f"    {d['invoice_id']}  {d['action']} goes to its Twilio skill (not run in this demo)")

        reminded = [d for d in decisions if d["action"] == "paypal_remind"]   # the debtor pays after a touch that went out
        if not reminded:
            print("no reminder went out: the demo cannot continue", file=sys.stderr)
            return 1
        paid = max(reminded, key=lambda d: d["due_cents"])
        pid = paid["paypal_invoice_id"]
        step(4, f"{paid['debtor_name']} pays {paid['invoice_id']} ({usd(paid['due_cents'])}); PayPal sends INVOICING.INVOICE.PAID")
        fake.pay(pid)
        raw = json.dumps({"id": "WH-DEMO-1", "event_type": "INVOICING.INVOICE.PAID", "resource_type": "invoices",
                          "resource": {"invoice": {"id": pid}}}, separators=(",", ":")).encode()
        for verdict, text in (("FAILURE", "signature PayPal does not verify (the fake answers FAILURE)"),
                              ("SUCCESS", "verified signature, then GET of the invoice (event amounts are never trusted)"),
                              ("SUCCESS", "same event delivered again")):
            fake.verification, before = verdict, booked(con)
            out = handle_webhook(rail, con, SIG, raw, "WEBHOOKID1")
            print(f"    {text} -> {out['status']}, ledger +{usd(booked(con) - before)}")

    step(5 if fake else 3, "sync by GET (the path without a public URL): re-reads the invoices still open")
    results = sync_paid(rail, con)
    delta = sum(r["delta_cents"] for r in results)
    errors = sum(r["status"] == "error" for r in results)
    print(f"    re-read {len(results)} open invoices sent on PayPal (the paid one is closed: not re-read); booked {usd(delta)} more; errors {errors}"
          f"; attempts labeled {resolve_attempts(con, datetime.now(timezone.utc))}")
    earned = con.execute("SELECT concept, amount_cents FROM ledger WHERE kind = 'earn' AND is_seed = 0").fetchall()
    print("    ledger (earns that are not seed): " + ("; ".join(f"{c} {usd(v)}" for c, v in earned) or "none yet"))
    if not fake:
        print(f"    next: pay a sent invoice with a sandbox buyer account, then: python3 scripts/paypal-sync.py --db {path}")
    con.close()

    print(f"\nDB: {path}\nDashboard: see For judges in the README (needs fastapi and uvicorn). Or: sqlite3 {path} 'select * from ledger where is_seed = 0'")
    return 1 if errors or (fake and delta) else 0


if __name__ == "__main__":
    sys.exit(main())
