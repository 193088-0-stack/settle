#!/usr/bin/env python3
"""paypal-handoff.py — the Twilio skill reports whether the sms or the call it was handed was placed.

    python3 scripts/paypal-handoff.py --db app/settle.db --attempt 12 --done       # placed (answered or not)
    python3 scripts/paypal-handoff.py --db app/settle.db --attempt 12 --not-done   # could not be placed

paypal-plan.py --execute prints the attempt id of every sms or call it hands off. Only a handoff confirmed with
--done can be credited with a later payment (rails/decide.confirm_handoff); one reported --not-done, or never
confirmed within the attribution window, ends 'not_placed', and P_pay does not count it. Local DB only: no
credentials and no network. Confirming the same attempt twice is refused (exit 1).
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

from rails.decide import confirm_handoff  # noqa: E402
from rails.paypal import RailError  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--attempt", type=int, required=True)
    done = ap.add_mutually_exclusive_group(required=True)
    done.add_argument("--done", action="store_true")
    done.add_argument("--not-done", action="store_true")
    a = ap.parse_args(argv)
    con = sqlite3.connect(a.db, isolation_level=None)
    try:
        out = confirm_handoff(con, a.attempt, a.done, datetime.now(timezone.utc))
    except RailError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    finally:
        con.close()
    print(json.dumps(out, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
