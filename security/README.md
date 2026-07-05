# Settle — egress-allowlist sandbox (security/)

Fallback for **R1** in `RISKS.md`: NemoClaw is not available today. This is a
Docker squid forward-proxy that enforces the same allow/deny contract declared
in `/opt/settle/policy.yaml` — a real security boundary, not a mock.

## Files

- `../policy.yaml` — the declarative allowlist. Source of truth.
- `generate-squid-conf.py` — parses `policy.yaml` and writes `squid.conf`.
  policy.yaml is not decorative: every `network.allow[].host` becomes a squid
  `acl allowed_dst dstdomain <host>` line, and `network.default: deny` becomes
  the trailing `http_access deny all`.
- `squid.conf` — generated output (gitignore-able; regenerate any time with
  `python3 generate-squid-conf.py`). Checked-in copy reflects the last run.
- `docker-compose.yml` — defines the `settle-sandbox` topology (below).
- `../scripts/demo-403.sh` — the on-camera demo (owned by root task, not this
  dir, per the file-ownership split).

## Topology

```
settle-agent  --(only route)-->  settle-proxy  --(egress)-->  internet
     |                                |
     +---------- settle-sandbox ------+   (docker network, internal: true)
                                       |
                                       +----- settle-egress -----> internet
```

- **settle-sandbox**: a Docker network created with `internal: true`. Containers
  on it get NO default route to the internet at all — Docker doesn't attach a
  gateway. `settle-agent` is on this network ONLY.
- **settle-proxy**: dual-homed — on `settle-sandbox` (so `settle-agent` can
  reach it) AND on `settle-egress` (a normal bridge network, so the proxy
  itself can reach the real internet). It's the single choke point.
- **settle-agent**: `curlimages/curl`, sleeps forever, used as the "workload"
  container for demo purposes. Stands in for whatever process would need
  controlled egress in production (e.g. a NemoClaw-sandboxed agent).

This means there are two independent layers of enforcement, and the demo
proves both:
1. Application-layer: squid's `dstdomain` allowlist (403 on deny).
2. Network-layer: `settle-agent` has no route out at all if it ever tried to
   skip the proxy — `internal: true` isn't just a squid config, it's enforced
   by the Linux network stack / Docker bridge itself.

## Why CONNECT, not GET/POST verb enforcement

All four allowlisted hosts (`api.stripe.com`, `api.twilio.com`,
`api.elevenlabs.io`, `api.resend.com`) are HTTPS. A forward proxy sees HTTPS
traffic only as an opaque `CONNECT host:port` — everything after the TLS
handshake (including the HTTP method) is encrypted and invisible to squid.
So `verbs: [GET, POST]` in `policy.yaml` is recorded and echoed into
`squid.conf` as a comment for documentation/audit purposes, but the real
enforceable boundary squid gives us is **(host, port) allow/deny**. That is
exactly what's demoed: a non-allowlisted **host** gets 403 on the CONNECT
itself, before any TLS/HTTP verb is even negotiated. This is stated here
explicitly rather than left implied — verb-level policy would need either
plain-HTTP endpoints or TLS termination (mTLS/inspection), neither of which
is in scope for a 4-hour fallback.

## Reading the proof: `%{http_connect}` vs `%{http_code}`

For an HTTPS request through an HTTP proxy, curl's `-w '%{http_code}'`
reports the status of the *tunneled* request — but if squid denies the
`CONNECT`, the tunnel never opens, so there's no tunneled request and
`%{http_code}` reads `000`. The proxy's own decision is `%{http_connect}`:
- `200` → squid opened the tunnel (host is allowlisted).
- `403` → squid denied the tunnel (`X-Squid-Error: ERR_ACCESS_DENIED`,
  verified in `squid`'s own response headers during build — see
  `BUILD-NOTES.md`).

`demo-403.sh` keys its ALLOWED/BLOCKED verdicts on `%{http_connect}`, and
additionally prints the tunneled request's real `%{http_code}` for the
allowed case (proof the connection isn't just "open" but actually reaches
the real upstream, e.g. Stripe answers with a genuine HTTP 401/404 — a real
server, not a stub).

## Regenerating after a policy.yaml change

```bash
python3 /opt/settle/security/generate-squid-conf.py
docker compose -f /opt/settle/security/docker-compose.yml up -d --force-recreate settle-proxy
```

(`demo-403.sh` does exactly this, every run — so it's always testing the
current policy.yaml, never a stale config.)

## Honest limitations (say this on camera if asked)

- **Not NemoClaw.** No credential-broker injection is actually implemented —
  `credentials.broker: true` in `policy.yaml` documents the *intent* (the
  model should never see raw API tokens; a broker would inject them at the
  proxy/egress layer). This fallback only implements the network-allowlist
  layer, which is the part RISKS.md R1 explicitly asks for ("demostrar 403 a
  host no permitido").
- **`observability.atif: true`** is likewise intent, not a live NeMo Relay
  integration. The honest stand-in is squid's own `access.log`
  (`docker exec settle-proxy tail -f /var/log/squid/access.log`), which does
  give a real, append-only audit trail of every allow/deny decision.
- **Verb-level enforcement** doesn't exist for HTTPS hosts, as explained
  above — this is a fundamental property of TLS, not a bug in this build.
- squid's default-deny error page is generic ("ERR_ACCESS_DENIED"); it does
  not distinguish "wrong verb" from "wrong host" from "wrong port" — the
  demo's blocked case is host-based, which is the one RISKS.md asks for.
