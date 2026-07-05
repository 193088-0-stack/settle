#!/usr/bin/env bash
# demo-403.sh — on-camera proof of Settle's egress-allowlist sandbox.
#
# RISKS.md R1: NemoClaw is not available today. This is the Docker fallback —
# a squid forward-proxy enforcing the SAME allow/deny contract declared in
# policy.yaml. This script is idempotent: safe to re-run any number of times.
#
# What it proves, in order:
#   1) policy.yaml (source of truth) -> squid.conf is regenerated fresh, not stale.
#   2) settle-agent, reaching out THROUGH settle-proxy, to an ALLOWED host,
#      gets a real response from the real upstream (proves the tunnel opened).
#   3) settle-agent, reaching out THROUGH settle-proxy, to a NON-allowlisted
#      host, gets HTTP 403 from squid on the CONNECT itself.
#   4) settle-agent, trying to bypass the proxy entirely (direct egress), has
#      NO route out at all — settle-sandbox is a docker `internal: true`
#      network, so the proxy is the only door.
#
# Note on evidence: for HTTPS, curl's `%{http_code}` reports the status of the
# tunneled request, not the CONNECT itself — a denied CONNECT never reaches
# the tunneled request, so that variable reads "000". The CONNECT's own status
# (200 = tunnel opened, 403 = squid denied it) is `%{http_connect}`, verified
# against squid's actual response headers (`X-Squid-Error: ERR_ACCESS_DENIED`)
# during build. That is the field this script keys its ALLOWED/BLOCKED calls on.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SETTLE_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SEC_DIR="$SETTLE_ROOT/security"

ALLOWED_HOST="${1:-api.stripe.com}"
BLOCKED_HOST="${2:-example.com}"

hr()   { printf '%s\n' "------------------------------------------------------------"; }
bold() { printf '\033[1m%s\033[0m\n' "$*"; }

hr
bold "SETTLE SANDBOX DEMO — egress allowlist (RISKS.md R1 fallback for NemoClaw)"
echo "Source of truth: $SETTLE_ROOT/policy.yaml"
hr

echo
echo "[1/5] Regenerating squid.conf from policy.yaml ..."
python3 "$SEC_DIR/generate-squid-conf.py" || { echo "FATAL: generator failed"; exit 1; }

echo
echo "[2/5] Bringing up settle-sandbox (idempotent: create-if-missing, recreate proxy so config is fresh) ..."
docker compose -f "$SEC_DIR/docker-compose.yml" up -d --force-recreate settle-proxy >/tmp/settle-demo-compose.log 2>&1
docker compose -f "$SEC_DIR/docker-compose.yml" up -d settle-agent >>/tmp/settle-demo-compose.log 2>&1
if ! docker ps --filter name=settle-proxy --filter status=running -q | grep -q .; then
  echo "FATAL: settle-proxy did not start. Log:"; cat /tmp/settle-demo-compose.log; exit 1
fi

echo "      waiting for squid to accept connections ..."
for i in $(seq 1 20); do
  docker exec settle-proxy squid -k check >/dev/null 2>&1 && break
  sleep 1
done

fetch_via_proxy() {
  # prints: "<http_connect> <http_code>"
  docker exec settle-agent curl -s -o /dev/null \
    -w '%{http_connect} %{http_code}' --max-time 8 \
    -x "http://settle-proxy:3128" "https://${1}/" 2>/dev/null
}

echo
echo "[3/5] ALLOWED host through settle-proxy: https://${ALLOWED_HOST}/"
read -r A_CONNECT A_CODE <<<"$(fetch_via_proxy "$ALLOWED_HOST")"
hr
if [ "$A_CONNECT" = "200" ]; then
  bold "ALLOWED  ✅  ${ALLOWED_HOST} -> tunnel opened (CONNECT ${A_CONNECT}), upstream responded HTTP ${A_CODE}"
else
  bold "UNEXPECTED for allowed host ${ALLOWED_HOST}: CONNECT=${A_CONNECT} http_code=${A_CODE} (expected CONNECT 200)"
fi
hr

echo
echo "[4/5] BLOCKED (non-allowlisted) host through settle-proxy: https://${BLOCKED_HOST}/"
read -r B_CONNECT B_CODE <<<"$(fetch_via_proxy "$BLOCKED_HOST")"
hr
if [ "$B_CONNECT" = "403" ]; then
  bold "BLOCKED  ⛔  ${BLOCKED_HOST} -> 403"
else
  bold "UNEXPECTED for blocked host ${BLOCKED_HOST}: CONNECT=${B_CONNECT} http_code=${B_CODE} (expected 403)"
fi
hr

echo
echo "[5/5] Bonus — direct egress bypass (no proxy) from settle-agent, should have NO route out:"
DIRECT_CODE="$(docker exec settle-agent curl -s -o /dev/null -w '%{http_code}' --max-time 5 --noproxy '*' "https://${BLOCKED_HOST}/" 2>/dev/null)"
hr
if [ "$DIRECT_CODE" = "000" ] || [ -z "$DIRECT_CODE" ]; then
  bold "BYPASS BLOCKED  ⛔  direct egress from settle-agent -> no route (settle-sandbox network is internal:true)"
else
  bold "UNEXPECTED: direct egress from settle-agent got http_code=${DIRECT_CODE} (should have failed)"
fi
hr

echo
echo "Proof — squid access.log (last 5 lines, real allow/deny decisions, not just this script's claims):"
docker exec settle-proxy tail -n 5 /var/log/squid/access.log 2>/dev/null || echo "(no access.log yet)"

echo
echo "policy.yaml (source of truth for everything above):"
cat "$SETTLE_ROOT/policy.yaml"
