"""rails/decide.py — PayPal-aware decision layer for Settle (deterministic; a model never picks a number).

For every open invoice it prices each possible touch before taking it:

    EV(a) = P_pay(debtor, channel(a)) x (due - paypal_fee(due)) - cost(a)

- due is what is still open: invoice amount minus what the ledger already booked for it (rails/paypal.py).
- paypal_fee is PayPal's published US Invoicing rate (table below), paid only when the debtor pays.
- P_pay is the paid share of the debtor's *resolved* past attempts on that channel. With fewer than MIN_N resolved
  attempts it is unknown, and an unknown P never justifies spending money ("no data, no spend").
- The first touch is always the PayPal invoice itself (free to send, and it is the pay link). After that the choice is
  argmax EV over {paypal_remind (free), sms, voz}, jointly across invoices so that paid touches fit the run's budget
  (default 0): an exact multiple-choice knapsack, not a heuristic.
- One touch per invoice per REMIND_EVERY_DAYS (policy of this repo, not a PayPal rule). Opt-out or missing consent
  blocks everything, PayPal's own email included. A paid touch with EV < 0 is refused and its expected loss is
  recorded: that is the loss Settle avoided by not taking it.
- resolve_attempts() closes the loop: a PayPal touch, or a handoff (sms/voz) its skill confirmed as placed, is 'paid'
  if a recovery was booked after it and before the next touch (last-touch attribution, our policy), 'no_answer' once
  the window passes without one. execute() records sms/voz touches before handing them to the Twilio skills (so the
  cadence sees them) and returns the attempt id; confirm_handoff() records whether the call or sms was placed. A
  handoff never confirmed, or reported as not placed, ends 'not_placed': never credited, and P_pay does not count it.
- Before any follow-up touch (remind, sms, voz) execute() GETs the PayPal invoice and stops unless PayPal still awaits
  payment (rails.paypal.AWAITING), so a paid or cancelled invoice is never touched (Ayanami's review of 6a3acd0).

Contract and sources: docs/PAYPAL-RAIL.md. Stdlib only.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from functools import reduce
from math import gcd

from rails.paypal import AWAITING, Ambiguous, Blocked, PayPalRail, RailError, points_back, qa, still_awaited

# PayPal US, "Invoicing Transaction Rates" (paypal.com/us/business/paypal-business-fees, read 2026-10-14 07:50 CST):
#   "PayPal Checkout, Pay with Venmo, or PayPal Guest Checkout" 3.49% + fixed fee
#   "Standard Credit and Debit Card Payments, Apple Pay, or other third-party wallets" 2.99% + fixed fee
#   "PayPal Pay Later options" 4.99% + fixed fee
#   "Pay by Bank (ACH)" 1% (capped at $10.00 per transaction)
#   international: "All Payment Types through Invoicing Transactions" 1.50%; fixed fee "US dollar 0.49 USD"
FEE_RATES = {"paypal_checkout": Decimal("0.0349"), "card": Decimal("0.0299"), "pay_later": Decimal("0.0499"),
             "ach": Decimal("0.01")}
FEE_INTL = Decimal("0.0150")
FEE_FIXED_CENTS = 49
ACH_CAP_CENTS = 1000
COST_CENTS = {"email": 0, "sms": 8, "voz": 120}   # scripts/settle-decide.py; PayPal sends its own emails for free
CHANNEL = {"paypal_send": "email", "paypal_remind": "email", "sms": "sms", "voz": "voz"}
MIN_N = 5
REMIND_EVERY_DAYS = 7
SEND_CLAIM_TTL = timedelta(minutes=15)   # a send claimed longer ago is taken as left by a run that died


def _cents(d: Decimal) -> int:
    return int(d.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def paypal_fee_cents(amount_cents: int, method: str = "paypal_checkout", international: bool = False) -> int:
    """PayPal's fee on a paid invoice, in cents. Rounding to the cent (half up) is ours; PayPal's is not published."""
    if amount_cents <= 0:
        return 0
    intl = _cents(amount_cents * FEE_INTL) if international else 0
    if method == "ach":  # the ACH row has no fixed fee and a $10.00 cap
        return min(_cents(amount_cents * FEE_RATES["ach"]), ACH_CAP_CENTS) + intl
    return _cents(amount_cents * FEE_RATES[method]) + intl + FEE_FIXED_CENTS


def p_pay(con: sqlite3.Connection, debtor_id: str, channel: str, min_n: int = MIN_N):
    """(P, n) from resolved attempts (outcome not NULL). P is None when n < min_n."""
    n, paid = con.execute("SELECT COUNT(*), COALESCE(SUM(outcome = 'paid'), 0) FROM attempts"
                          " WHERE debtor_id = ? AND channel = ? AND outcome IS NOT NULL AND outcome != 'not_placed'",
                          (debtor_id, channel)).fetchone()
    return (Decimal(paid) / Decimal(n) if n >= min_n else None), n


def _booked(con, invoice_id: str) -> int:
    return con.execute("SELECT COALESCE(SUM(amount_cents), 0) FROM ledger WHERE kind = 'earn' AND concept = ?",
                       (f"recovery_{invoice_id}",)).fetchone()[0]


def _meta(raw) -> dict:
    try:
        return json.loads(raw or "{}") or {}
    except ValueError:
        return {}


def _real(meta: dict) -> bool:
    """False for a handoff its skill has not confirmed as placed (pending, legacy without the key, or not_done), and
    for a PayPal touch still pending: claimed, but its run never recorded that the POST went out (hole 3a)."""
    if meta.get("claim") == "pending":
        return False
    return meta.get("rail") != "handoff" or meta.get("handoff") == "done"


def _parse(ts: str) -> datetime:
    t = datetime.fromisoformat(ts)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _allocate(pending: list[dict], budget_cents: int) -> None:
    """One touch per invoice, maximizing total EV with total paid cost <= budget: an exact multiple-choice knapsack
    in whole cents (costs divided by their gcd). A free touch with no data counts as EV 0. Ties go to the cheaper
    touch. Not a ratio heuristic: with enough budget the higher EV wins."""
    menus = [[o for o in d["options"] if o["eligible"]] for d in pending]
    g = reduce(gcd, [o["cost_cents"] for m in menus for o in m if o["cost_cents"]], 0) or 1
    cap = max(budget_cents, 0) // g
    val = [[round((o["ev_cents"] or 0) * 100) for o in m] for m in menus]        # hundredths of a cent, exact
    neg = float("-inf")                                          # kept for clarity: with skip, no state is infeasible
    best, picks = [0] * (cap + 1), []
    for m, v in zip(menus, val):
        new, pick = best[:], [None] * (cap + 1)                  # None = skip this invoice (value 0, cost 0)
        for b in range(cap + 1):
            for j, o in enumerate(m):
                c = o["cost_cents"] // g
                if c > b or best[b - c] == neg:
                    continue
                tot = best[b - c] + v[j]
                cur = 0 if pick[b] is None else m[pick[b]]["cost_cents"]
                # ties: the cheaper touch wins; a free touch beats skipping, a paid one does not
                if tot > new[b] or (tot == new[b] and (o["cost_cents"] < cur or pick[b] is None and not o["cost_cents"])):
                    new[b], pick[b] = tot, j
        picks.append(pick)
        best = new
    b = cap
    for i in range(len(pending) - 1, -1, -1):
        d, m = pending[i], menus[i]
        j = picks[i][b]
        if j is None:
            for other in m:
                other["why"] = "over_budget" if (other["ev_cents"] or 0) > 0 else "zero_ev"
            d.update(action="skip", reason="no_eligible_touch")
            continue
        o = m[j]
        b -= o["cost_cents"] // g
        chosen_ev = o["ev_cents"] or 0
        for other in m:
            if other is not o and other["cost_cents"]:
                other["why"] = ("over_budget" if (other["ev_cents"] or 0) > chosen_ev
                                else "free_touch_better" if not o["cost_cents"] else "lower_ev")
        d.update(action=o["action"], ev_cents=o["ev_cents"],
                 reason="first touch: the PayPal invoice is the pay link" if o["action"] == "paypal_send"
                 else ("paid touch: argmax EV within the budget" if o["cost_cents"]
                       else "free touch: best EV without spending"))


def plan(con: sqlite3.Connection, now: datetime, budget_cents: int = 0, method: str = "paypal_checkout",
         international: bool = False, remind_every_days: int = REMIND_EVERY_DAYS, min_n: int = MIN_N) -> list[dict]:
    """One decision per open invoice, best EV first. Pure read: nothing is sent and nothing is written."""
    now = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    rows = con.execute("SELECT i.id, i.amount_cents, i.metadata_json, d.id, d.name, d.consent, d.opt_out,"
                       " d.contact_email, d.contact_phone FROM invoices i JOIN debtors d ON d.id = i.debtor_id"
                       " WHERE i.status = 'open' ORDER BY i.id").fetchall()
    out = []
    for inv_id, amount, meta, debtor_id, name, consent, opt_out, email, phone in rows:
        meta = _meta(meta)
        due = amount - _booked(con, inv_id)
        fee = paypal_fee_cents(due, method, international)
        d = {"invoice_id": inv_id, "debtor_id": debtor_id, "debtor_name": name, "due_cents": due, "fee_cents": fee,
             "paypal_invoice_id": meta.get("paypal_invoice_id"), "options": [], "refused": [],
             "action": None, "reason": None, "ev_cents": None}
        out.append(d)
        if opt_out or not consent:
            d.update(action="blocked", reason="debtor_opted_out" if opt_out else "debtor_consent_missing")
            continue
        if not email:
            d.update(action="blocked", reason="contact_email_missing")  # PayPal reaches the debtor by email only
            continue
        ps = meta.get("paypal_status")              # last read by paypal-sync (rails.paypal.sync_paid)
        if ps and ps not in AWAITING:
            d.update(action="skip", reason=f"paypal_status_{ps}: PayPal no longer awaits payment")
            continue
        if due <= fee:
            d.update(action="skip", reason="paypal_fee_exceeds_due")
            continue
        touches = [_parse(s) for (s,) in con.execute("SELECT ts FROM attempts WHERE invoice_id = ?", (inv_id,))]
        last = max(touches) if touches else None
        if last and now - last < timedelta(days=remind_every_days):
            nxt = (last + timedelta(days=remind_every_days)).isoformat()
            d.update(action="wait", reason=f"last touch {last.isoformat()}; next touch from {nxt}")
            continue
        actions = ["paypal_remind", "sms", "voz"] if meta.get("paypal_sent") else ["paypal_send"]
        for a in actions:
            ch = CHANNEL[a]
            p, n = p_pay(con, debtor_id, ch, min_n)
            cost = COST_CENTS[ch]
            opt = {"action": a, "channel": ch, "p_pay": None if p is None else float(round(p, 4)), "n": n,
                   "cost_cents": cost, "ev_cents": None, "eligible": True, "why": None}
            if p is not None:
                opt["ev_cents"] = float((p * (due - fee) - cost).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
            if a == "paypal_send":
                pass                                           # the invoice itself: always sent once consented
            elif ch in ("sms", "voz") and not phone:
                opt.update(eligible=False, why="no_phone")
            elif p is None:
                if cost:                                       # no data, no spend
                    opt.update(eligible=False, why=f"no_data(n={n}<{min_n})")
            elif cost and opt["ev_cents"] < 0:
                opt.update(eligible=False, why="negative_ev")
                d["refused"].append({"action": a, "expected_loss_cents": -opt["ev_cents"]})
            d["options"].append(opt)
    _allocate([d for d in out if d["action"] is None], budget_cents)
    rank = {"paypal_send": 0, "paypal_remind": 0, "sms": 0, "voz": 0, "wait": 1, "skip": 2, "blocked": 3}
    out.sort(key=lambda d: (rank[d["action"]], -(d["ev_cents"] or 0), d["invoice_id"]))
    return out


def _tx(con: sqlite3.Connection):
    if con.in_transaction:
        raise RailError("caller has an open transaction")
    con.execute("BEGIN IMMEDIATE")


def _write(con: sqlite3.Connection, *stmts) -> None:
    """Run (sql, params) pairs in one short write transaction. Never held across a network call."""
    _tx(con)
    try:
        for sql, params in stmts:
            con.execute(sql, params)
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


def record(con: sqlite3.Connection, decisions: list[dict], now: datetime) -> int:
    """Append one 'decision' row per invoice (amount 0) to the append-only ledger, as skills/settle-prioritize.md
    step 4 does (concept prioritize_<invoice>). Returns rows written."""
    _write(con, *[("INSERT INTO ledger (ts, kind, concept, amount_cents, metadata_json, is_seed)"
                   " VALUES (?, 'decision', ?, 0, ?, 0)",
                   (now.isoformat(), f"prioritize_{d['invoice_id']}", json.dumps(d, sort_keys=True)))
                  for d in decisions])
    return len(decisions)


RELEASE = "UPDATE invoices SET metadata_json = json_remove(metadata_json, '$.paypal_claim') WHERE id = ?"
UNCLAIM = "DELETE FROM attempts WHERE id = ? AND json_extract(metadata_json, '$.claim') = 'pending'"
# already_sent: PayPal emailed the debtor at a time Settle does not know. The new pending touch goes only if an earlier
# PayPal send of this invoice already holds the cadence (the lost send's own pending touch); any other touch does not
# count (Ayanami, b642b39 H1). If none does (the invoice was sent outside Settle), it stays, so no reminder follows.
UNCLAIM_IF_HELD = UNCLAIM + (" AND EXISTS (SELECT 1 FROM attempts AS o WHERE o.invoice_id = attempts.invoice_id"
                             " AND o.id != attempts.id AND json_extract(o.metadata_json, '$.rail') = 'paypal'"
                             " AND json_extract(o.metadata_json, '$.action') = 'paypal_send')")


def _after_error(con: sqlite3.Connection, inv_id: str, att_id: int, emailing: bool, e: Exception) -> None:
    """After a PayPal call raised, the claim always goes. The pending touch goes only when no email can have reached the
    debtor: the error came before the emailing POST (/send, /remind), or that POST was refused for sure (a 4xx, or a
    check that stopped it before it left: QA gate, spec check, token). Any other end of the emailing POST is not a
    refusal (rails.paypal.Ambiguous: no answer, a 5xx, an unexpected status or body; or an error the rail does not
    know): PayPal may have emailed the debtor, so the touch stays pending, holds the 7-day cadence and is never credited
    (Asuka's review of R1-R4, H1: before, a lost answer deleted it and the next run, a minute later, emailed the debtor
    again). The price: if that POST really failed, the next touch waits 7 days."""
    refused = isinstance(e, (Blocked, RailError)) and not isinstance(e, Ambiguous)
    if emailing and not refused:
        _write(con, (RELEASE, (inv_id,)))
    else:
        _write(con, (RELEASE, (inv_id,)), (UNCLAIM, (att_id,)))


def _claim(con: sqlite3.Connection, inv_id: str, a: str, when: datetime) -> tuple[dict, int]:
    """Claim a PayPal send or reminder under the write lock, before any POST, so two overlapping runs never send two
    invoices for one debt, nor two reminders (Ayanami's review of 9f42d80, (1)). paypal_sent and the cadence are read
    again here. Returns the fresh metadata without the claim, and the id of the touch, written here as pending (hole
    3a, R1/R2): if the write after a good POST fails, the touch already holds the cadence, so no second POST goes out
    when the claim expires. A pending touch is never credited (_real). A claim younger than SEND_CLAIM_TTL stops the
    other run; an older one is taken as left by a run that died, and is replaced: a draft already stored is reused,
    one created but not stored stays an unsent draft in PayPal."""
    at = datetime.now(timezone.utc)
    _tx(con)
    try:
        raw, debtor_id = con.execute("SELECT metadata_json, debtor_id FROM invoices WHERE id = ?", (inv_id,)).fetchone()
        meta = _meta(raw)
        if a == "paypal_send" and meta.get("paypal_sent"):
            raise RailError("already sent on PayPal: plan is stale")
        last = [_parse(s) for (s,) in con.execute("SELECT ts FROM attempts WHERE invoice_id = ?", (inv_id,))]
        if last and when - max(last) < timedelta(days=REMIND_EVERY_DAYS):
            raise RailError("touched inside the cadence window: plan is stale")
        claim = meta.get("paypal_claim")
        if claim and at - _parse(claim) < SEND_CLAIM_TTL:
            raise RailError(f"another run claimed this invoice at {claim}: plan is stale")
        meta["paypal_claim"] = at.isoformat()
        con.execute("UPDATE invoices SET metadata_json = ? WHERE id = ?", (json.dumps(meta), inv_id))
        att_id = con.execute("INSERT INTO attempts (ts, invoice_id, debtor_id, channel, outcome, cost_cents,"
                             " metadata_json) VALUES (?, ?, ?, 'email', NULL, 0, ?)",
                             (when.isoformat(), inv_id, debtor_id,
                              json.dumps({"rail": "paypal", "action": a, "claim": "pending"}))).lastrowid
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    del meta["paypal_claim"]
    return meta, att_id


def execute(rail: PayPalRail, con: sqlite3.Connection, d: dict, note: str, now: datetime) -> dict:
    """Carry out one PayPal decision. sms/voz are handed to the Twilio skills; blocked/wait/skip never call PayPal.
    The rail's QA gate runs again on fresh debtor data before every PayPal call."""
    a = d["action"]
    if a in ("blocked", "wait", "skip"):
        return {"status": "no_call", "action": a}
    row = con.execute("SELECT i.amount_cents, i.metadata_json, d.id, d.name, d.contact_email, d.consent, d.opt_out,"
                      " d.language, d.contact_phone FROM invoices i JOIN debtors d ON d.id = i.debtor_id"
                      " WHERE i.id = ? AND i.status = 'open'", (d["invoice_id"],)).fetchone()
    if row is None:
        raise RailError("invoice is not open: plan is stale")
    amount, meta, debtor_id, name, email, consent, opt_out, lang, phone = row
    inv_id = d["invoice_id"]
    debtor = {"id": debtor_id, "name": name, "contact_email": email, "consent": consent, "opt_out": opt_out,
              "language": lang}
    meta = _meta(meta)
    touches = [_parse(s) for (s,) in con.execute("SELECT ts FROM attempts WHERE invoice_id = ?", (inv_id,))]
    when = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    if touches and when - max(touches) < timedelta(days=REMIND_EVERY_DAYS):
        raise RailError("touched inside the cadence window: plan is stale")
    if a in ("sms", "voz"):
        # A paid touch is carried out by a Twilio skill, but Settle records it here, before the handoff: the cadence
        # then holds for every channel (Ayanami's review, 09:19). It is credited only once the skill confirms it.
        if opt_out or not consent:
            raise Blocked("debtor opted out or consent missing: plan is stale")
        if not phone:
            raise RailError("no phone: plan is stale")
        if not meta.get("paypal_sent"):
            raise RailError("not sent on PayPal yet: plan is stale")
        still_awaited(rail, meta["paypal_invoice_id"], inv_id)    # never call about a paid or cancelled invoice
        _tx(con)
        try:
            last = [_parse(s) for (s,) in con.execute("SELECT ts FROM attempts WHERE invoice_id = ?", (inv_id,))]
            if last and when - max(last) < timedelta(days=REMIND_EVERY_DAYS):   # re-check under the write lock
                raise RailError("touched inside the cadence window: plan is stale")
            claim = _meta(con.execute("SELECT metadata_json FROM invoices WHERE id = ?", (inv_id,)).fetchone()[0]
                          ).get("paypal_claim")     # a PayPal send or reminder in flight is a touch too
            if claim and datetime.now(timezone.utc) - _parse(claim) < SEND_CLAIM_TTL:
                raise RailError(f"another run claimed this invoice at {claim}: plan is stale")
            att_id = con.execute("INSERT INTO attempts (ts, invoice_id, debtor_id, channel, outcome, cost_cents,"
                                 " metadata_json) VALUES (?, ?, ?, ?, NULL, ?, ?)",
                                 (now.isoformat(), inv_id, debtor_id, a, COST_CENTS[a],
                                  json.dumps({"rail": "handoff", "action": a, "handoff": "pending"}))).lastrowid
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        return {"status": "handoff", "skill": "settle-place-call" if a == "voz" else "settle-send-sms",
                "attempt_id": att_id}
    writes = []
    if a == "paypal_send":
        meta, att_id = _claim(con, inv_id, a, when)
        emailing = False
        try:
            pid = meta.get("paypal_invoice_id")
            if pid:                 # a draft left by an earlier run is reused, never duplicated. Did its send go out?
                inv = rail.get(pid)
                if not points_back(inv, pid, inv_id):
                    raise RailError("PayPal invoice does not point back to this Settle invoice")
                if inv.get("status") != "DRAFT":
                    # PayPal already sent it: an earlier POST went out and its answer or its last write was lost. No
                    # second /send (what PayPal answers to one is not measured); record what PayPal says. No new touch
                    # when an earlier one already holds the cadence; if none does (sent outside Settle), this one stays
                    # pending and holds it, so no reminder follows a minute later (UNCLAIM_IF_HELD).
                    link = ((inv.get("detail") or {}).get("metadata") or {}).get("recipient_view_url")
                    _write(con, ("UPDATE invoices SET metadata_json = json_set(json_remove(metadata_json,"
                                 " '$.paypal_claim'), '$.paypal_sent', json('true')),"
                                 " pay_link_url = COALESCE(?, pay_link_url) WHERE id = ?", (link, inv_id)),
                           (UNCLAIM_IF_HELD, (att_id,)))
                    return {"status": "already_sent", "action": a, "paypal_invoice_id": pid}
            else:   # a draft never emails the debtor: if its creation has no answer, the touch goes (see _after_error)
                meta["paypal_invoice_id"] = rail.create_draft({"id": inv_id, "amount_cents": amount}, debtor, note)
                _write(con, ("UPDATE invoices SET metadata_json = json_set(metadata_json, '$.paypal_invoice_id', ?)"
                             " WHERE id = ?", (meta["paypal_invoice_id"], inv_id)))      # keeps the claim
            emailing = True                                     # from here on, PayPal may email the debtor
            sent = rail.send(meta["paypal_invoice_id"], debtor, note)
        except Exception as e:
            _after_error(con, inv_id, att_id, emailing, e)
            raise
        meta["paypal_sent"] = True                   # only these two keys change: what others wrote meanwhile stays
        writes.append(("UPDATE invoices SET metadata_json = json_set(json_remove(metadata_json, '$.paypal_claim'),"
                       " '$.paypal_sent', json('true')), pay_link_url = ? WHERE id = ?", (sent.get("href"), inv_id)))
    elif a == "paypal_remind":
        if not meta.get("paypal_sent"):
            raise RailError("not sent on PayPal yet: plan is stale")
        qa(debtor, note)                                          # local gate first: a blocked debtor costs no call
        meta, att_id = _claim(con, inv_id, a, when)
        emailing = False
        try:
            still_awaited(rail, meta["paypal_invoice_id"], inv_id)    # never remind a paid or cancelled invoice
            emailing = True                                           # from here on, PayPal may email the debtor
            rail.remind(meta["paypal_invoice_id"], debtor, note)
        except Exception as e:
            _after_error(con, inv_id, att_id, emailing, e)
            raise
        writes.append((RELEASE, (inv_id,)))
    else:
        raise RailError(f"unknown action {a}")
    writes.append(("UPDATE attempts SET metadata_json = ? WHERE id = ?",       # the POST went out: a real touch
                   (json.dumps({"rail": "paypal", "action": a}), att_id)))
    _write(con, *writes)
    return {"status": "done", "action": a, "paypal_invoice_id": meta["paypal_invoice_id"]}


def confirm_handoff(con: sqlite3.Connection, attempt_id: int, done: bool, now: datetime) -> dict:
    """Called by the Twilio skill (or scripts/paypal-handoff.py) once the sms or the call was placed (done=True) or
    could not be (done=False). Only a handoff confirmed as placed can be credited with a payment; one reported as not
    placed ends 'not_placed' now and P_pay does not count it. Confirming twice is refused. The cadence is unchanged:
    the touch was recorded when it was handed off, placed or not."""
    now = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    _tx(con)
    try:
        row = con.execute("SELECT outcome, metadata_json FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        meta = _meta(row[1]) if row else {}
        if meta.get("rail") != "handoff":
            raise RailError("not a handoff attempt")
        if row[0] is not None or meta.get("handoff", "pending") != "pending":
            raise RailError("handoff already confirmed or resolved")
        meta.update(handoff="done" if done else "not_done", confirmed_at=now.isoformat())
        con.execute("UPDATE attempts SET metadata_json = ?, outcome = ? WHERE id = ?",
                    (json.dumps(meta), None if done else "not_placed", attempt_id))
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return {"attempt_id": attempt_id, "handoff": meta["handoff"]}


def resolve_attempts(con: sqlite3.Connection, now: datetime, window_days: int = REMIND_EVERY_DAYS) -> dict:
    """Give an outcome to open touches (outcome NULL): 'paid' when a recovery for the invoice was booked after the
    touch, before the next touch and within window_days; 'no_answer' when a newer touch exists or the window passed.
    Our attribution policy (last touch, fixed window), so P_pay learns from what PayPal actually paid and, for a given
    ledger, the result does not depend on when this runs. A handoff counts only if its skill confirmed it as placed:
    one still unconfirmed when its window passes ends 'not_placed' (never credited, not counted by P_pay), and an
    unconfirmed handoff does not close the previous touch's window. Limit: the ledger books a payment when the webhook
    or paypal-sync sees it, not at PayPal's payment time (Ayanami's review of 6a3acd0, note 2); --execute syncs first,
    so the lag is at most one run."""
    now = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    counts = {"paid": 0, "no_answer": 0, "not_placed": 0, "open": 0}
    _tx(con)
    try:
        rows = con.execute("SELECT id, ts, invoice_id, metadata_json FROM attempts WHERE outcome IS NULL"
                           " AND invoice_id IS NOT NULL AND json_extract(metadata_json, '$.rail') IN ('paypal', 'handoff')"
                           " ORDER BY ts").fetchall()
        live = []
        for att_id, ts, inv, raw in rows:                # first: handoffs nobody confirmed as placed are never credited
            if _real(_meta(raw)):
                live.append((att_id, ts, inv))
            elif now - _parse(ts) >= timedelta(days=window_days):
                con.execute("UPDATE attempts SET outcome = 'not_placed' WHERE id = ?", (att_id,))
                counts["not_placed"] += 1
            else:
                counts["open"] += 1
        for att_id, ts, inv in live:
            t0 = _parse(ts)
            later = [(t, _meta(m), o) for (s, m, o) in con.execute(
                "SELECT ts, metadata_json, outcome FROM attempts WHERE invoice_id = ? AND id != ?", (inv, att_id))
                if (t := _parse(s)) > t0]
            nxt = [t for t, m, o in later if _real(m)]
            t1 = min(nxt) if nxt else None
            end = min(t1, t0 + timedelta(days=window_days)) if t1 else t0 + timedelta(days=window_days)
            if any(o is None and not _real(m) and t < end for t, m, o in later):
                counts["open"] += 1                      # a handoff inside this window is unconfirmed: decide later
                continue
            paid = any(t0 <= _parse(s) < end for (s,) in con.execute(
                "SELECT ts FROM ledger WHERE kind = 'earn' AND concept = ?", (f"recovery_{inv}",)))
            if paid:
                outcome = "paid"
            elif t1 is not None or now - t0 >= timedelta(days=window_days):
                outcome = "no_answer"
            else:
                counts["open"] += 1
                continue
            con.execute("UPDATE attempts SET outcome = ? WHERE id = ?", (outcome, att_id))
            counts[outcome] += 1
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return counts
