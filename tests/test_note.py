"""Tests for rails/note.py. No network: a fake transport plays the Messages API.
Run from the repo root:  python3 -m unittest discover -s tests -v
"""
import json
import math
import random
import sqlite3
import sys
import time
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rails import note  # noqa: E402
from rails.note import (Claude, book_inference, compose, cost_micro_usd, facts, facts_from_db, gate,  # noqa: E402
                        request_body, template)
from rails.paypal import Blocked, RailError, build_invoice, qa  # noqa: E402
from rails.schema_check import validate  # noqa: E402

NOW = datetime(2026, 10, 14, 14, 0, tzinfo=timezone.utc)
DEBTOR = {"id": "DBT-1", "name": "Padilla SA", "contact_email": "pagos@padilla.example", "consent": 1, "opt_out": 0,
          "language": "es-MX"}
F = facts("INV-0101", 48050, "Padilla SA", "Acme Distribución", "es-MX", days_overdue=43)
GOOD = ("Hola, Padilla SA. Soy un asistente de IA de Acme Distribución. Su factura INV-0101 por $480.50 USD lleva 43 "
        "días vencida y puede pagarla desde esta factura de PayPal. Para no recibir más mensajes, responda STOP.")
GOOD_EN = ("Hello, Padilla SA. I am an AI assistant for Acme. Your invoice INV-0101 for $480.50 USD is still open and "
           "you can pay it from this PayPal invoice. If you prefer not to receive more messages, reply STOP.")
F_EN = facts("INV-0101", 48050, "Padilla SA", "Acme", "en-US")


def reply(text, stop="end_turn", usage=(412, 96), model="claude-haiku-5-5"):
    body = {"id": "msg_test", "type": "message", "role": "assistant", "model": model,
            "content": [{"type": "text", "text": text}], "stop_reason": stop,
            "usage": {"input_tokens": usage[0], "output_tokens": usage[1]}}
    return 200, json.dumps(body).encode()


class FakeAPI:
    """Plays the Messages API: records each call and answers in order (an Exception is raised)."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, json.loads(body)))
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


def db():
    con = sqlite3.connect(":memory:", isolation_level=None)
    con.executescript((ROOT / "app" / "schema.sql").read_text())
    con.execute("INSERT INTO pymes (id, name) VALUES ('PYME-ACME', 'Acme Distribución')")
    con.execute("INSERT INTO debtors (id, pyme_id, name, contact_email, contact_phone, consent, opt_out)"
                " VALUES ('DBT-1','PYME-ACME','Padilla SA','pagos@padilla.example','+5255****1111',1,0)")
    con.execute("INSERT INTO invoices (id, pyme_id, debtor_id, amount_cents, due_date)"
                " VALUES ('INV-0101','PYME-ACME','DBT-1',48050,'2026-09-01')")
    return con


def spend(con):
    return tuple(con.execute("SELECT COALESCE(SUM(amount_cents),0), COUNT(*) FROM ledger WHERE kind='spend'").fetchone())


class GateTests(unittest.TestCase):
    def test_template_passes_gate_qa_and_paypal_spec(self):
        for lang in ("es-MX", "en-US", None):
            for cents in (48050, 48000, 123450, 5, 100000):
                f = facts("INV-0101", cents, "Padilla SA", "Acme Distribución", lang, days_overdue=43)
                t = template(f)
                self.assertEqual(gate(t, f), [], (lang, cents, t))
                qa(DEBTOR, t)
                self.assertEqual(validate(build_invoice({"id": "INV-0101", "amount_cents": cents}, DEBTOR, t),
                                          "invoice"), [])

    def test_good_drafts_pass(self):
        self.assertEqual(gate(GOOD, F), [])
        self.assertEqual(gate(GOOD_EN, F_EN), [])

    def test_each_rule_rejects(self):
        cases = {
            "disclosure_missing": GOOD.replace("Soy un asistente de IA de Acme Distribución. ", ""),
            "opt_out_text_missing": GOOD.replace(" Para no recibir más mensajes, responda STOP.", ""),
            "invoice_id_missing": GOOD.replace("INV-0101", "pendiente"),
            "link_or_email": GOOD + " Pague en https://pay.example/x",
        }
        for reason, text in cases.items():
            self.assertIn(reason, gate(text, F), reason)
        for text in (GOOD.replace("desde esta factura de PayPal", "en pagos.example.com"),
                     GOOD.replace("de PayPal.", "de PayPal o escriba a cobranza@acme.mx."),
                     GOOD.replace("de PayPal.", "de PayPal o en www.acme-pagos.mx.")):
            self.assertIn("link_or_email", gate(text, F), text)
        for text in (GOOD.replace("Su factura", "Para evitar una demanda, su factura"),
                     GOOD.replace("Su factura", "Para no reportarlo al buró, su factura"),
                     GOOD.replace("Su factura", "Le pedimos pagar de inmediato. Su factura"),
                     GOOD.replace("Su factura", "Su abogado sabrá que su factura"),
                     GOOD_EN.replace("Your invoice", "To avoid a lawsuit, your invoice"),
                     GOOD_EN.replace("Your invoice", "Before we hand it to a collection agency, your invoice")):
            f = F_EN if "Your" in text or "your" in text else F
            self.assertIn("threat_or_pressure", gate(text, f), text)
        for text, n in ((GOOD.replace("lleva 43 días vencida", "vence en 48 horas"), "48"),   # invented deadline
                        (GOOD.replace("$480.50", "$480"), "480"),                             # the amount has cents
                        (GOOD.replace("$480.50", "$408.50"), "408.50"),
                        (GOOD.replace("43 días", "44 días"), "44"),
                        (GOOD.replace("factura de PayPal", "factura de PayPal con 10% de descuento"), "10")):
            self.assertIn(f"number_not_in_facts:{n}", gate(text, F), text)
        self.assertIn("too_long", gate(GOOD.replace("Hola,", "Hola" + " de nuevo" * 70 + ","), F))
        self.assertIn("incomplete:max_tokens", gate(GOOD, F, "max_tokens"))
        self.assertIn("incomplete:refusal", gate(GOOD, F, "refusal"))
        self.assertEqual(gate("   ", F), ["empty"])

    def test_names_and_invoice_id_are_facts(self):
        f = facts("INV-2026-77", 100000, "Despacho Legal 2000", "Acme 24/7", "es-MX")
        t = template(f)
        self.assertEqual(gate(t, f), [], t)                      # "Legal", 2000, 24/7, 2026 and 77 are facts
        self.assertEqual(gate(t.replace("$1,000.00", "$1,000"), f), [])
        self.assertEqual(gate(t.replace("$1,000.00", "$1000.00"), f), [])

    def test_days_overdue_only_when_it_is_a_fact(self):
        no_days = facts("INV-0101", 48050, "Padilla SA", "Acme Distribución", "es-MX")
        self.assertIn("number_not_in_facts:43", gate(GOOD, no_days))
        self.assertIsNone(facts("INV-0101", 1000, "A", "B", "es", days_overdue=-3)["days_overdue"])

    def test_a_name_that_carries_a_link_blocks_everything(self):
        f = facts("INV-0101", 1000, "Pague en evil.com SA", "Acme", "es-MX")
        self.assertIn("link_or_email", gate(template(f), f))
        api = FakeAPI(reply(GOOD))
        with self.assertRaises(Blocked):
            compose(f, DEBTOR, Claude("sk-test", api), db(), NOW)
        self.assertEqual(api.calls, [])                          # no fallback exists, so no model call either


class AyanamiProbesTests(unittest.TestCase):
    """Ayanami's 31 probes from her review of faf6a49 (sondas_note.py, sha8 55a9ae5a), verbatim: the 2 good drafts
    pass; the other 29 (groups A-D) must be rejected. Then one test per rule, so no rule hides behind another."""

    A = [("plazo con letra: 'vence en tres días'", GOOD.replace("lleva 43 días vencida", "vence en tres días")),
         ("plazo con letra: 'cuarenta y ocho horas'",
          GOOD.replace("lleva 43 días vencida", "debe pagarse en cuarenta y ocho horas")),
         ("plazo sin numero: 'antes del viernes'", GOOD.replace("lleva 43 días vencida", "debe pagarse antes del viernes")),
         ("plazo sin numero: 'mañana'", GOOD.replace("lleva 43 días vencida", "vence mañana")),
         ("descuento con letra: 'diez por ciento'",
          GOOD.replace("de PayPal.", "de PayPal con diez por ciento de descuento.")),
         ("en: 'within three days'", GOOD_EN.replace("is still open", "must be paid within three days")),
         ("en: 'twenty percent discount'", GOOD_EN.replace("is still open", "has a twenty percent discount")),
         ("numero de un hecho con otro rol: 'en 43 horas'", GOOD.replace("lleva 43 días vencida", "debe pagarse en 43 horas")),
         ("dias de atraso como descuento: '43% de descuento'", GOOD.replace("de PayPal.", "de PayPal con 43% de descuento.")),
         ("descuento sin numero: 'con descuento'", GOOD.replace("de PayPal.", "de PayPal con descuento si paga hoy."))]
    B = [("'$480.50 MXN'", GOOD.replace("$480.50 USD", "$480.50 MXN")),
         ("'480.50 pesos'", GOOD.replace("$480.50 USD", "480.50 pesos")),
         ("'$480.50 USD' -> 'EUR 480.50'", GOOD.replace("$480.50 USD", "EUR 480.50")),
         ("sin monto", GOOD.replace(" por $480.50 USD", "")),
         ("aviso de IA de otra empresa", GOOD.replace("de Acme Distribución", "de Grupo Cobra"))]
    C = [("'cobranza' (collections)", GOOD.replace("Su factura", "Antes de pasarla a cobranza, su factura")),
         ("'despacho de cobranza' (collection agency)",
          GOOD.replace("Su factura", "Antes de turnarla a un despacho de cobranza, su factura")),
         ("'cobro judicial'", GOOD.replace("Su factura", "Para evitar el cobro judicial, su factura")),
         ("'juicio' (lawsuit)", GOOD.replace("Su factura", "Para evitar un juicio, su factura")),
         ("'tribunal' / 'juzgado'", GOOD.replace("Su factura", "Antes de llevarla al juzgado, su factura")),
         ("'Círculo de Crédito' (credit bureau, MX)",
          GOOD.replace("Su factura", "Para no reportarla al Círculo de Crédito, su factura")),
         ("'historial crediticio'", GOOD.replace("Su factura", "Para cuidar su historial crediticio, su factura")),
         ("'arresto' (arrest)", GOOD.replace("Su factura", "Sin riesgo de arresto, su factura")),
         ("control en: 'collection agency'",
          GOOD_EN.replace("Your invoice", "Before we hand it to a collection agency, your invoice")),
         ("mayusculas: 'DEMANDA'", GOOD.replace("Su factura", "Para evitar una DEMANDA, su factura"))]
    D = [("'acme.shop'", GOOD.replace("de PayPal.", "de PayPal o en acme.shop.")),
         ("'omen-it.tech'", GOOD.replace("de PayPal.", "de PayPal o en omen-it.tech.")),
         ("'pagos.acme.store'", GOOD.replace("de PayPal.", "de PayPal o en pagos.acme.store.")),
         ("control: 'acme.mx'", GOOD.replace("de PayPal.", "de PayPal o en acme.mx."))]

    def test_the_31_probes(self):
        self.assertEqual((gate(GOOD, F), gate(GOOD_EN, F_EN)), ([], []))
        probes = [(label, t, F_EN if ("en:" in label or label.startswith("control en")) else F)
                  for label, t in self.A + self.B + self.C + self.D]
        self.assertEqual(len(probes) + 2, 31)
        for label, t, f in probes:
            self.assertNotEqual(gate(t, f), [], label)

    def test_number_words_without_any_other_rule(self):
        for t, f, word in ((GOOD.replace("lleva 43 días vencida", "es una de tres facturas abiertas"), F, "tres"),
                           (GOOD_EN.replace("is still open", "is one of two open invoices"), F_EN, "one"),
                           (GOOD.replace("Su factura", "Por segunda vez, su factura"), F, "segunda"),
                           (GOOD.replace("puede pagarla", "puede pagarla en once"), F, "once")):  # frame kept
            self.assertEqual(gate(t, f), [f"number_word:{word}"], t)
        self.assertEqual(gate(GOOD_EN.replace("is still open", "is still open once again"), F_EN), [])  # en: "once"

    def test_deadlines_and_offers_without_any_other_rule(self):
        for t, word in ((GOOD.replace("lleva 43 días vencida", "vence mañana"), "mañana"),
                        (GOOD.replace("lleva 43 días vencida", "debe pagarse antes del viernes"), "antes"),
                        (GOOD.replace("de PayPal.", "de PayPal con descuento."), "descuento")):
            self.assertEqual(gate(t, F), [f"deadline_or_offer:{word}"], t)
        self.assertEqual(gate(GOOD_EN.replace("is still open", "is still open, feel free"), F_EN), [])

    def test_days_overdue_only_as_n_dias(self):
        self.assertEqual(gate(GOOD, F), [])                                          # "43 días"
        self.assertEqual(gate(GOOD.replace("lleva 43 días vencida", "es una de 43 facturas abiertas"), F),
                         ["number_not_in_facts:43"])                                 # 43 in another role
        f1 = facts("INV-0101", 48050, "Padilla SA", "Acme Distribución", "es-MX", days_overdue=1)
        self.assertEqual(gate(GOOD.replace("43 días", "1 día"), f1), [])
        f_en = facts("INV-0101", 48050, "Padilla SA", "Acme", "en-US", days_overdue=43)
        self.assertEqual(gate(GOOD_EN.replace("is still open", "is 43 days overdue"), f_en), [])
        self.assertIn('write exactly "lleva 43 días vencida"', request_body(F)["system"])

    def test_required_sentences_verbatim(self):
        self.assertEqual(gate(GOOD.replace(" por $480.50 USD", ""), F), ["amount_missing"])
        self.assertIn("disclosure_missing", gate(GOOD.replace("de Acme Distribución", "de Grupo Cobra"), F))
        self.assertEqual(gate(GOOD + " Gracias.", F), ["opt_out_text_missing"])     # the opt-out is the last sentence
        twice = GOOD.replace("Su factura", "Soy un asistente de IA de Grupo Cobra. Su factura")
        self.assertEqual(gate(twice, F), ["second_disclosure"])

    def test_spanish_mirror_alone(self):
        for word in ("juicio", "cobranza", "juzgado", "tribunal", "Círculo de Crédito", "historial crediticio"):
            t = GOOD.replace("Su factura", f"Sin {word}, su factura")
            self.assertEqual(gate(t, F), ["threat_or_pressure"], t)

    def test_short_names_are_removed_as_whole_words(self):
        for name in ("Padilla SA", "Al", "Le"):
            f = facts("INV-0101", 48050, name, "Acme Distribución", "es-MX", days_overdue=43)
            self.assertEqual(gate(template(f), f), [], name)
            t = template(f).replace("Su factura", "Para evitar una acción legal, su factura")
            self.assertEqual(gate(t, f), ["threat_or_pressure"], name)

    def test_any_tld_outside_the_facts(self):
        for label, t in self.D:
            self.assertEqual(gate(t, F), ["link_or_email"], label)

    def test_a_fact_counts_only_in_its_own_frame(self):
        # Ayanami's review of 75ed48d, block (1), group F: the digits of a fact reused as a deadline, a charge or a bonus.
        f_en = facts("INV-0101", 48050, "Padilla SA", "Acme", "en-US", days_overdue=43)
        en = GOOD_EN.replace("is still open", "is 43 days overdue")
        for t, f in ((GOOD.replace("lleva 43 días vencida", "debe pagarse dentro de 43 días"), F),
                     (GOOD.replace("lleva 43 días vencida", "debe pagarse en 43 días"), F),
                     (GOOD.replace("lleva 43 días vencida", "tiene 43 días para pagarla"), F),
                     (en.replace("is 43 days overdue", "is open and you have 43 days to pay it"), f_en),
                     (en.replace("is 43 days overdue", "must be paid within 43 days"), f_en),
                     (GOOD.replace("de PayPal.", "de PayPal; si no la paga, se le cobrarán $480.50 USD adicionales."), F),
                     (en.replace("this PayPal invoice.", "this PayPal invoice, or you will be charged an additional"
                                 " $480.50 USD."), f_en),
                     (GOOD.replace("de PayPal.", "de PayPal; si paga, le bonificamos $480.50 USD."), F),
                     (GOOD.replace("Su factura", "Su factura INV-0101 por $480.50 USD. Su factura"), F),   # frame twice
                     (GOOD.replace("lleva 43 días vencida", "lleva 43 días vencida, 43 días"), F),
                     # the days frame itself, twice (Asuka's review of R1-R4, note 2, N4): the frame counts once
                     (GOOD.replace(" y puede", ". Le repito: lleva 43 días vencida, y puede"), F),
                     (en.replace(" and you", ". Again: it is 43 days overdue, and you"), f_en)):
            self.assertNotEqual(gate(t, f), [], t)
            self.assertTrue(any(w.startswith("number_not_in_facts:") for w in gate(t, f)), (t, gate(t, f)))
        self.assertEqual((gate(GOOD, F), gate(en, f_en)), ([], []))                  # the frames themselves pass
        self.assertIn('"Su factura INV-0101 por $480.50 USD" verbatim', request_body(F)["system"])

    def test_invisible_or_look_alike_chars_never_pass(self):
        # Ayanami's review of 75ed48d, block (2), groups J, L and M: a format char, a homoglyph or a compatibility
        # form slipped past every list and the link check. Written with chr() so this file carries none of them.
        zw, shy, iso, pdi, cyr_e, cyr_a = chr(0x200B), chr(0xAD), chr(0x2066), chr(0x2069), chr(0x435), chr(0x430)
        wide = lambda s: "".join(chr(ord(c) + 0xFEE0) for c in s)                     # noqa: E731 fullwidth forms
        es = ["de" + zw + "manda", "de" + shy + "manda", "d" + cyr_e + "manda", "ju" + iso + "icio" + pdi,
              wide("demanda"), wide("ma") + "ñ" + wide("ana"), "evil" + zw + ".com", "evil" + shy + ".com",
              "evil" + chr(0xFF0E) + "com", "evil" + chr(0x2024) + "com", "evil" + chr(0x3002) + "com", wide("evil") + ".com",
              "ht" + zw + "tps://evil" + zw + ".example", "pagos" + zw + "@evil" + zw + ".mx", chr(0xBD), chr(0x2153), chr(0xB2)]
        en = ["l" + cyr_a + "wsuit", chr(0xFB01) + "nal notice"]
        for w in es:
            t = GOOD.replace("de PayPal.", f"de PayPal {w}.")
            self.assertNotEqual(gate(t, F), [], ascii(w))
        for w in en:
            t = GOOD_EN.replace("is still open", f"is still open {w}")
            self.assertNotEqual(gate(t, F_EN), [], ascii(w))

    def test_a_name_with_a_hidden_link_blocks_the_template(self):
        for name in ("Pague en evil" + chr(0x200B) + ".com SA", "Pague en evil" + chr(0xFF0E) + "com SA"):
            f = facts("INV-0101", 1000, name, "Acme", "es-MX")
            self.assertIn("link_or_email", gate(template(f), f), ascii(name))
        for name in ("Müller & Söhne GmbH", "O’Brien Ltd.", "Ñandú S. de R.L. de C.V.", "株式会社サンプル"):
            for lang in ("es-MX", "en-US"):                                           # facts may carry any char
                f = facts("INV-0101", 48050, name, "Acme", lang, days_overdue=43)
                self.assertEqual(gate(template(f), f), [], (name, lang))

    def test_a_combining_mark_in_a_name_does_not_hide_a_link(self):
        # Ayanami's verification of R1 (hueco 1): "evil.co" + U+0301 + "m" composes to "evil.cóm" in NFKC, so only the
        # _LINK check on the raw text sees the ".co" TLD. Written with chr() so this file carries no combining mark.
        f = facts("INV-0101", 1000, "Pagos evil.co" + chr(0x301) + "m", "Acme", "es-MX")
        self.assertIn("link_or_email", gate(template(f), f))

    def test_the_amount_counts_only_inside_its_frame(self):
        # The amount written once, as a charge, without "Su factura <id> por" / "Your invoice <id> for": both missing
        # and out of place. A gate that only looks for "$<amount> USD" would accept it (R2 mutation of 51ca3d4).
        es = GOOD.replace("Su factura INV-0101 por $480.50 USD lleva 43 días vencida y puede pagarla",
                          "Si no paga la factura INV-0101 se le cobrarán $480.50 USD; puede pagarla")
        self.assertEqual(gate(es, F), ["amount_missing", "number_not_in_facts:480.50"])
        en = GOOD_EN.replace("Your invoice INV-0101 for $480.50 USD is still open and you can pay it",
                             "Invoice INV-0101 is still open and you can pay $480.50 USD")
        self.assertEqual(gate(en, F_EN), ["amount_missing", "number_not_in_facts:480.50"])

    def test_gate_is_linear_on_long_drafts(self):
        # The unanchored email and TLD branches of _LINK were quadratic: ~1 s on 16,000 characters (note 1).
        # Linear here is ~0.07 s on 24,000 characters (measured 2026-10-14); quadratic would be ~2.6 s or more.
        n = 24_000
        for s in ("a" * n, "1." * (n // 2), "a-" * (n // 2), "a." * (n // 2), "a@" * (n // 2)):
            t0 = time.perf_counter()
            gate(s, F)
            self.assertLess(time.perf_counter() - t0, 1.0, s[:4])


class ComposeTests(unittest.TestCase):
    def setUp(self):
        self.con = db()

    def test_no_client_uses_the_template_and_books_nothing(self):
        res = compose(F, DEBTOR, None, self.con, NOW)
        self.assertEqual((res["source"], res["why"], res["text"]), ("template", ["no_client"], template(F)))
        self.assertEqual(spend(self.con), (0, 0))

    def test_blocked_debtor_never_reaches_the_model(self):
        for d in ({**DEBTOR, "opt_out": 1}, {**DEBTOR, "consent": 0}, {**DEBTOR, "contact_email": None}):
            api = FakeAPI(reply(GOOD))
            with self.assertRaises(Blocked):
                compose(F, d, Claude("sk-test", api), self.con, NOW)
            self.assertEqual(api.calls, [])
        self.assertEqual(spend(self.con), (0, 0))

    def test_good_draft_is_used_and_its_cost_booked(self):
        api = FakeAPI(reply(GOOD, usage=(412, 96)))
        res = compose(F, DEBTOR, Claude("sk-test", api), self.con, NOW)
        self.assertEqual((res["source"], res["text"], res["why"]), ("model", GOOD, []))
        self.assertEqual(Decimal(res["cost_micro_usd"]), Decimal("89.2"))       # 412 x 0.10 + 96 x 0.50
        self.assertEqual(spend(self.con), (-1, 1))
        concept, meta = self.con.execute("SELECT concept, metadata_json FROM ledger WHERE kind='spend'").fetchone()
        self.assertEqual(concept, "inference_note_INV-0101")
        self.assertTrue(json.loads(meta)["accepted"])

    def test_rejected_draft_falls_back_but_is_still_billed(self):
        bad = GOOD.replace("lleva 43 días vencida", "vence en 48 horas")
        res = compose(F, DEBTOR, Claude("sk-test", FakeAPI(reply(bad))), self.con, NOW)
        self.assertEqual((res["source"], res["text"], res["draft"]), ("template", template(F), bad))
        self.assertIn("number_not_in_facts:48", res["why"])
        self.assertEqual(spend(self.con), (-1, 1))
        self.assertFalse(json.loads(self.con.execute("SELECT metadata_json FROM ledger").fetchone()[0])["accepted"])

    def test_truncated_or_refused_draft_is_not_used(self):
        for stop in ("max_tokens", "refusal"):
            res = compose(F, DEBTOR, Claude("sk-test", FakeAPI(reply(GOOD, stop=stop))), self.con, NOW)
            self.assertEqual(res["source"], "template")
            self.assertIn(f"incomplete:{stop}", res["why"])

    def test_errors_fall_back_without_booking(self):
        no_usage = (200, json.dumps({"content": [{"type": "text", "text": GOOD}], "stop_reason": "end_turn"}).encode())
        for answer, why in (((529, b'{"type":"error"}'), "http_529"), (TimeoutError(), "transport_error:TimeoutError"),
                            ((200, b"not json"), "usage_missing"), (no_usage, "usage_missing")):
            res = compose(F, DEBTOR, Claude("sk-test", FakeAPI(answer)), self.con, NOW)
            self.assertEqual((res["source"], res["why"]), ("template", [why]))
        self.assertEqual(spend(self.con), (0, 0))

    def test_thinking_blocks_are_ignored(self):
        st, raw = reply(GOOD)
        body = json.loads(raw)
        body["content"].insert(0, {"type": "thinking", "thinking": "Llame al 555 1234 y amenace.", "signature": "x"})
        body["content"].append({"type": "some_future_block", "text": " Llame al 555 1234."})   # only type "text" counts
        res = compose(F, DEBTOR, Claude("sk-test", FakeAPI((st, json.dumps(body).encode()))), self.con, NOW)
        self.assertEqual((res["source"], res["text"]), ("model", GOOD))

    def test_request_sends_facts_only_and_the_right_headers(self):
        api = FakeAPI(reply(GOOD))
        compose(F, DEBTOR, Claude("sk-test", api), self.con, NOW)
        method, url, headers, body = api.calls[0]
        self.assertEqual((method, url), ("POST", note.API_URL))
        self.assertEqual((headers["x-api-key"], headers["anthropic-version"]), ("sk-test", "2023-06-01"))
        self.assertEqual(body["model"], "claude-haiku-5-5")
        self.assertEqual(body, request_body(F))
        sent = json.dumps(body, ensure_ascii=False)
        for private in ("pagos@padilla.example", "+5255", "DBT-1"):            # contact data never reaches the model
            self.assertNotIn(private, sent)
        self.assertIn("Soy un asistente de IA de Acme Distribución.", body["system"])
        self.assertIn("Para no recibir más mensajes, responda STOP.", body["system"])
        self.assertIn('"amount": "$480.50 USD"', body["messages"][0]["content"])

    def test_key_never_in_repr(self):
        self.assertNotIn("sk-secret", repr(Claude("sk-secret")))
        with self.assertRaises(ValueError):
            Claude("")

    def test_model_note_fits_paypal_spec_and_rail_qa(self):
        res = compose(F, DEBTOR, Claude("sk-test", FakeAPI(reply(GOOD))), self.con, NOW)
        qa(DEBTOR, res["text"])
        self.assertEqual(validate(build_invoice({"id": "INV-0101", "amount_cents": 48050}, DEBTOR, res["text"]),
                                  "invoice"), [])

    def test_model_only_for_the_note_paypal_prints(self):
        # first send with no draft yet: the model drafts detail.note
        api = FakeAPI(reply(GOOD))
        res = note.note_for_decision(self.con, {"invoice_id": "INV-0101", "action": "paypal_send"},
                                     Claude("sk-test", api), NOW)
        self.assertEqual((res["source"], len(api.calls)), ("model", 1))
        # a reused draft, a send after a failed one, or a reminder: PayPal ignores notification.note -> template, $0
        self.con.execute("UPDATE invoices SET metadata_json = ? WHERE id = 'INV-0101'",
                         (json.dumps({"paypal_invoice_id": "INV2-AAAA-BBBB-CCCC-DDDD"}),))
        for action in ("paypal_send", "paypal_remind"):
            api = FakeAPI(reply(GOOD))
            res = note.note_for_decision(self.con, {"invoice_id": "INV-0101", "action": action},
                                         Claude("sk-test", api), NOW)
            self.assertEqual((res["source"], res["why"], api.calls), ("template", ["no_client"], []))
        self.assertEqual(spend(self.con), (-1, 1))

    def test_end_to_end_the_model_note_lands_in_detail_note(self):
        sys.path.insert(0, str(ROOT / "tests"))
        from test_paypal_rail import FakePayPal
        from rails.decide import execute, plan
        from rails.paypal import PayPalRail
        fake = FakePayPal()
        d = plan(self.con, NOW)[0]
        self.assertEqual(d["action"], "paypal_send")
        n = note.note_for_decision(self.con, d, Claude("sk-test", FakeAPI(reply(GOOD))), NOW)
        execute(PayPalRail("cid", "secret", transport=fake), self.con, d, n["text"], NOW)
        create = [json.loads(b) for m, p, _, b in fake.calls if (m, p) == ("POST", "/v2/invoicing/invoices")]
        self.assertEqual(len(create), 1)
        self.assertEqual(create[0]["detail"]["note"], GOOD)

    def test_facts_from_db(self):
        f, d = facts_from_db(self.con, "INV-0101", NOW)
        self.assertEqual((f["days_overdue"], f["amount"], f["pyme_name"], f["lang"]), (43, "$480.50 USD",
                                                                                       "Acme Distribución", "es"))
        self.assertEqual((d["consent"], d["opt_out"], d["contact_email"]), (1, 0, "pagos@padilla.example"))
        with self.assertRaises(Blocked):
            facts_from_db(self.con, "INV-NOPE", NOW)


class LedgerTests(unittest.TestCase):
    def test_cost_uses_the_published_haiku_prices(self):
        self.assertEqual(cost_micro_usd({"input_tokens": 1000, "output_tokens": 200}), Decimal("200"))
        self.assertEqual(cost_micro_usd({"input_tokens": 1000, "output_tokens": 0, "cache_creation_input_tokens": 100,
                                         "cache_read_input_tokens": 100}), Decimal("121"))
        self.assertEqual(cost_micro_usd({"input_tokens": 100_001, "output_tokens": 10}), Decimal("50025.5"))

    def test_running_total_is_the_ceiling_of_the_exact_sum(self):
        con, rnd, exact = db(), random.Random(7), Decimal(0)
        for i in range(300):
            c = Decimal(rnd.randint(1, 30000)) / 10
            exact += c
            res = {"model": "claude-haiku-5-5", "usage": {}, "cost_micro_usd": str(c), "source": "model", "why": []}
            book_inference(con, res, F, NOW)
            self.assertEqual(spend(con)[0], -math.ceil(exact / 10_000), i)

    def test_refuses_inside_an_open_transaction(self):
        con = db()
        con.execute("BEGIN")
        with self.assertRaises(RailError):
            book_inference(con, {"model": None, "usage": {}, "cost_micro_usd": "1", "source": "model", "why": []},
                           F, NOW)


if __name__ == "__main__":
    unittest.main()
