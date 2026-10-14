#!/usr/bin/env python3
"""paypal-sync.py — book what PayPal says was paid, without a webhook; then let the decision layer learn from it.

    python3 scripts/paypal-sync.py --db app/settle.db
        # sandbox only; needs PAYPAL_CLIENT_ID / PAYPAL_CLIENT_SECRET in the environment or in
        # /etc/omen/agentes/paypal-sandbox.env (rails/env.py). Without them it refuses before any call (exit 2).

For every open Settle invoice already sent on PayPal: GET the PayPal invoice and book it once (rails/paypal.sync_paid,
the same idempotent booking as the webhook, so running it after a webhook books 0). Then resolve_attempts() labels
the PayPal touches paid / no_answer, which is what P_pay learns from. Prints one JSON line per invoice and a summary.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rails.decide import resolve_attempts  # noqa: E402
from rails.env import PAYPAL_ENV, paypal_credentials as credentials  # noqa: E402
from rails.paypal import PayPalRail, sync_paid  # noqa: E402


def main(argv=None, rail_factory=PayPalRail) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    a = ap.parse_args(argv)
    creds = credentials()
    if creds is None:
        print(f"refused: no sandbox credentials (env or {PAYPAL_ENV}); nothing was read", file=sys.stderr)
        return 2
    con = sqlite3.connect(a.db, isolation_level=None)
    results = sync_paid(rail_factory(*creds), con)
    for r in results:
        print(json.dumps(r, sort_keys=True))
    learned = resolve_attempts(con, datetime.now(timezone.utc))
    booked = sum(r["delta_cents"] for r in results)
    errors = sum(r["status"] == "error" for r in results)
    print(json.dumps({"invoices_read": len(results), "booked_cents": booked, "errors": errors,
                      "attempts_resolved": learned}, sort_keys=True))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
