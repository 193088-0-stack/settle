"""app/paypal_webhook.py — POST /paypal/webhook for the Settle sidecar (PayPal sandbox).

The route only moves bytes: rails/paypal.handle_webhook asks PayPal to verify the signature, re-reads the invoice by
GET and books it once in the ledger. A booked payment is pushed to the dashboard as an 'earn' event. Network calls run
in a worker thread, never on the event loop.

Answers: 200 for booked, duplicate, not booked, not ours (a PayPal invoice that does not point back to a Settle
invoice: permanent, so PayPal must not retry it) and ignored events (nothing left to do); 400 for a body that is not
JSON or a signature PayPal does not verify; 503 when PayPal is not configured on this box; 502 when verification, the
GET or the booking could not be completed (the event is not acknowledged and nothing was booked).
Configuration: PAYPAL_CLIENT_ID, PAYPAL_CLIENT_SECRET and PAYPAL_WEBHOOK_ID (rails/env.py).
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # repo root, for rails/

from rails.env import paypal_credentials, paypal_webhook_id  # noqa: E402
from rails.paypal import PayPalRail, handle_webhook  # noqa: E402


def rail_from_env() -> PayPalRail | None:
    creds = paypal_credentials()
    return PayPalRail(*creds) if creds else None


def make_router(db_path, broadcast, snapshot, rail_factory=rail_from_env, webhook_id=paypal_webhook_id) -> APIRouter:
    """db_path: callable -> SQLite path. broadcast: async callable(event dict). snapshot: callable -> dict with
    running_pnl_usd and cost_per_recovery_7d for the dashboard. rail_factory and webhook_id are read on each request
    until PayPal is configured; the rail is then kept so its OAuth token is reused."""
    router = APIRouter()
    state: dict = {}

    def _handle(rail: PayPalRail, wid: str, headers: dict, raw: bytes) -> dict:
        con = sqlite3.connect(db_path(), isolation_level=None, timeout=10)
        try:
            return handle_webhook(rail, con, headers, raw, wid)
        finally:
            con.close()

    @router.post("/paypal/webhook")
    async def paypal_webhook(request: Request):
        raw = await request.body()
        rail = state.get("rail") or rail_factory()
        wid = webhook_id()
        if rail is None or not wid:
            raise HTTPException(503, "paypal_not_configured")
        state["rail"] = rail
        try:
            event = json.loads(raw)
        except ValueError:
            raise HTTPException(400, "invalid_body")
        if not isinstance(event, dict):
            raise HTTPException(400, "invalid_body")
        try:
            res = await run_in_threadpool(_handle, rail, wid, dict(request.headers), raw)
        except Exception as e:  # PayPal retries a non-2xx; book_payment is one transaction, so nothing half-booked
            print(f"paypal webhook not completed: {type(e).__name__}: {e}", file=sys.stderr)
            raise HTTPException(502, "not_completed")
        if res["status"] == "rejected":
            raise HTTPException(400, "signature_not_verified")
        if res["status"] == "booked":
            await broadcast({"type": "earn", "rail": "paypal", "invoice_id": res.get("invoice_id"),
                             "paypal_status": res.get("paypal_status"),
                             "recovery_usd": res["delta_cents"] / 100, "commission_usd": 0.0, **snapshot()})
        return res

    return router
