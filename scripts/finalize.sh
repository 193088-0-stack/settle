#!/bin/bash
# finalize.sh — cierre one-shot para submission Settle
# Uso:
#   bash /opt/settle/scripts/finalize.sh sk_live_XXX whsec_XXX
#
# Hace todo lo human-only del checklist en <60s:
#   1. Mete Stripe keys al .env
#   2. Reinicia sidecar con env sourced
#   3. Verifica /health.stripe_mode == "live"
#   4. Crea Payment Link en Stripe LIVE ($40, meta invoice_id=INV-0124)
#   5. Genera QR PNG a /opt/settle/app/static/qr-mov1.png
#   6. Imprime la URL del Payment Link y valida QR sirve por Funnel
#
# Idempotente: si ya hay keys, actualiza. Si ya hay Payment Link, crea otro (no valida existencia previa).

set -euo pipefail

STRIPE_KEY="${1:-}"
WEBHOOK_SECRET="${2:-}"
ENV=/opt/settle/.env
PY=/opt/settle/.venv/bin/python

if [[ -z "$STRIPE_KEY" || -z "$WEBHOOK_SECRET" ]]; then
    echo "❌ Uso: bash finalize.sh sk_live_XXX whsec_XXX"
    exit 1
fi

if [[ "$STRIPE_KEY" != sk_live_* ]]; then
    echo "⚠️  Warning: STRIPE_SECRET_KEY no empieza con sk_live_ — ¿es test key?"
    echo "   El plan es earn LIVE. Continuando de todas formas."
fi

echo "[1/6] Escribiendo keys a $ENV..."
# Actualiza in-place o agrega
grep -q '^STRIPE_SECRET_KEY=' "$ENV" && sed -i "s|^STRIPE_SECRET_KEY=.*|STRIPE_SECRET_KEY=$STRIPE_KEY|" "$ENV" || echo "STRIPE_SECRET_KEY=$STRIPE_KEY" >> "$ENV"
grep -q '^STRIPE_WEBHOOK_SECRET=' "$ENV" && sed -i "s|^STRIPE_WEBHOOK_SECRET=.*|STRIPE_WEBHOOK_SECRET=$WEBHOOK_SECRET|" "$ENV" || echo "STRIPE_WEBHOOK_SECRET=$WEBHOOK_SECRET" >> "$ENV"
chmod 600 "$ENV"
echo "    ✅ keys escritas ($(wc -c < "$ENV") bytes, mode 600)"

echo "[2/6] Reiniciando sidecar..."
pkill -f 'uvicorn sidecar' 2>/dev/null || true
sleep 2
cd /opt/settle/app
set -a; source "$ENV"; set +a
nohup "$PY" -m uvicorn sidecar:app --host 127.0.0.1 --port 8444 \
    > /var/log/settle-sidecar.log 2>&1 & disown
sleep 4
if ! ss -tlnp | grep -q ':8444'; then
    echo "    ❌ sidecar no arrancó. Revisa /var/log/settle-sidecar.log"
    tail -20 /var/log/settle-sidecar.log
    exit 1
fi
echo "    ✅ sidecar corriendo en :8444"

echo "[3/6] Verificando /health..."
HEALTH=$(curl -s http://127.0.0.1:8444/health)
MODE=$(echo "$HEALTH" | grep -oE '"stripe_mode":"[^"]+"' | cut -d'"' -f4)
echo "    stripe_mode = $MODE"
if [[ "$MODE" != "live" ]]; then
    echo "    ❌ stripe_mode no es live. Health: $HEALTH"
    exit 1
fi
echo "    ✅ Stripe LIVE"

echo "[4/6] Creando Payment Link en Stripe (INV-0124, \$40)..."
LINK_JSON=$("$PY" - <<PYEOF
import stripe, json, os, sys
stripe.api_key = "$STRIPE_KEY"
try:
    price = stripe.Price.create(
        currency='usd',
        unit_amount=4000,
        product_data={'name': 'Settle — cobranza factura INV-0124 (Padilla SA)'},
    )
    link = stripe.PaymentLink.create(
        line_items=[{'price': price.id, 'quantity': 1}],
        metadata={'invoice_id': 'INV-0124', 'debtor': 'DBT-PADILLA', 'source': 'settle-hackathon'},
    )
    print(json.dumps({'ok': True, 'url': link.url, 'id': link.id}))
except Exception as e:
    print(json.dumps({'ok': False, 'error': str(e)}))
    sys.exit(1)
PYEOF
)
LINK_OK=$(echo "$LINK_JSON" | "$PY" -c 'import json,sys; print(json.load(sys.stdin).get("ok"))')
if [[ "$LINK_OK" != "True" ]]; then
    echo "    ❌ Falló Payment Link: $LINK_JSON"
    exit 1
fi
LINK_URL=$(echo "$LINK_JSON" | "$PY" -c 'import json,sys; print(json.load(sys.stdin)["url"])')
echo "    ✅ Payment Link: $LINK_URL"

echo "[5/6] Generando QR PNG..."
mkdir -p /opt/settle/app/static
qrencode -s 12 -m 4 -l M -o /opt/settle/app/static/qr-mov1.png "$LINK_URL"
QR_SIZE=$(wc -c < /opt/settle/app/static/qr-mov1.png)
echo "    ✅ QR generado ($QR_SIZE bytes)"

echo "[6/6] Verificando QR sirve via Funnel..."
sleep 1
FUNNEL_CODE=$(curl -s -o /dev/null -w '%{http_code}' https://<TAILSCALE_FUNNEL_DOMAIN>:10000/static/qr-mov1.png)
if [[ "$FUNNEL_CODE" != "200" ]]; then
    echo "    ⚠️  Funnel devolvió $FUNNEL_CODE para /static/qr-mov1.png (verifica con browser)"
else
    echo "    ✅ QR reachable: https://<TAILSCALE_FUNNEL_DOMAIN>:10000/static/qr-mov1.png"
fi

echo
echo "======================================================================="
echo "✅ FINALIZE COMPLETO"
echo "======================================================================="
echo "Payment Link URL (proyectar en video): $LINK_URL"
echo "QR PNG (para pantalla en video):       /opt/settle/app/static/qr-mov1.png"
echo "QR reachable en:                       https://<TAILSCALE_FUNNEL_DOMAIN>:10000/static/qr-mov1.png"
echo "Dashboard live:                        https://<TAILSCALE_FUNNEL_DOMAIN>:10000"
echo
echo "Siguiente paso: grabar video (ver VIDEO-SHOTLIST.md) y postear tweets (TWEETS-READY.txt)."
