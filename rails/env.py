"""rails/env.py — where Settle's PayPal and Anthropic settings come from (one place for the scripts and the sidecar).

Environment first, then the root-owned files the operator leaves on the box. Values are returned, never printed.
Stdlib only.
"""
from __future__ import annotations

import os
from pathlib import Path

PAYPAL_ENV = Path("/etc/omen/agentes/paypal-sandbox.env")
ANTHROPIC_ENV = Path("/etc/omen/agentes/anthropic.env")


def env_file(path: Path) -> dict:
    """KEY=value lines; blank lines and # comments are skipped. A missing or unreadable file is empty."""
    try:
        text = Path(path).read_text()
    except OSError:
        return {}
    return {k.strip(): v.strip() for k, v in (line.split("=", 1) for line in text.splitlines()
                                              if "=" in line and not line.lstrip().startswith("#"))}


def _get(name: str, path: Path) -> str | None:
    return os.environ.get(name) or env_file(path).get(name) or None


def paypal_credentials() -> tuple[str, str] | None:
    cid, sec = _get("PAYPAL_CLIENT_ID", PAYPAL_ENV), _get("PAYPAL_CLIENT_SECRET", PAYPAL_ENV)
    return (cid, sec) if cid and sec else None


def paypal_webhook_id() -> str | None:
    """The id PayPal assigns when the webhook URL is registered; only needed when Settle has a public HTTPS URL."""
    return _get("PAYPAL_WEBHOOK_ID", PAYPAL_ENV)


def anthropic_key() -> str | None:
    return _get("ANTHROPIC_API_KEY", ANTHROPIC_ENV)
