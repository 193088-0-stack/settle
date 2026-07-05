# BUILD-NOTES — Settle egress-allowlist sandbox (R1 fallback)

Built during the final ~4h hackathon crunch, 2026-06-30/07-01, on the server
`root@<SERVER_IP>`, project `/opt/settle`. Scope: MUST #3 (highest
differentiation) — a real egress-allowlist security sandbox standing in for
NemoClaw per `RISKS.md` R1 ("Docker con egress-allowlist (squid/iptables),
demostrar 403 a host no permitido, narrar honesto").

Files I own and created (nothing else touched):
- `/opt/settle/policy.yaml`
- `/opt/settle/security/generate-squid-conf.py`
- `/opt/settle/security/squid.conf` (generated artifact)
- `/opt/settle/security/docker-compose.yml`
- `/opt/settle/security/README.md`
- `/opt/settle/scripts/demo-403.sh`

`app/sidecar.py`, `app/dashboard.html`, `skills/*`, `scripts/seed_history.py`
were not read for edit purposes beyond a directory listing, and were not
modified. `infra-postgres-1` (unrelated container) was left untouched —
confirmed still `Up ... (healthy)` after all work below.

## What "matching the SETUP.md sketch" actually required

`SETUP.md`'s `policy.yaml` block uses lines like:
```
- host: api.stripe.com      ports: [443]  verbs: [GET, POST]
```
This is **not valid YAML** — multiple mapping keys on one line need commas or
`{}` flow-mapping syntax; PyYAML raises `ScannerError: mapping values are not
allowed here` on it verbatim. Since the task requires `policy.yaml` to be a
real, parsed source of truth (not decorative), I preserved every field, value,
and comment from the sketch but rewrote each `allow` entry as a valid YAML
flow-mapping: `{ host: api.stripe.com, ports: [443], verbs: [GET, POST] }`.
Same 4 hosts, same ports, same verbs, same `default: deny`,
`credentials.broker: true`, `observability.atif: true`. This is noted inline
in `policy.yaml` itself so it's not a silent deviation.

## Architecture actually built

```
settle-agent  --(only route)-->  settle-proxy  --(egress)-->  internet
     |                                |
     +---------- settle-sandbox ------+   (docker network, internal: true)
                                       |
                                       +----- settle-egress -----> internet
```

- `settle-sandbox` — Docker network, `internal: true`. No default route out.
  `settle-agent` (curlimages/curl, sleeps forever) lives only here.
- `settle-egress` — normal bridge network. Only `settle-proxy` is on it, so
  only the proxy itself can reach the real internet.
- `settle-proxy` — `ubuntu/squid:latest` (Canonical's official Squid 6.13
  image), dual-homed on both networks. `/etc/squid/squid.conf` is bind-mounted
  read-only from `security/squid.conf`, which is generated (not hand-edited)
  from `policy.yaml`.
- All Docker resources prefixed `settle-` as instructed: network
  `settle-sandbox`, network `settle-egress`, containers `settle-proxy` /
  `settle-agent`. Confirmed no collision with `infra_default` / `bridge` /
  `infra-postgres-1`.

`generate-squid-conf.py` reads `policy.yaml`, emits one
`acl allowed_dst dstdomain <host>` per allowlisted host, and a trailing
`http_access deny all` (from `network.default: deny`). This is what makes
`policy.yaml` a real source of truth: change a host in the YAML, re-run the
generator, `docker compose up -d --force-recreate settle-proxy`, and the
proxy's actual behavior changes to match — verified by editing the policy,
regenerating, and confirming `squid.conf` reflected the change (see below).

## The 403 mechanics (important, non-obvious, documented so it's not "should work")

For HTTPS, a forward proxy only ever sees an opaque `CONNECT host:port` —
squid cannot see GET/POST/etc. inside the encrypted tunnel. So:
- `verbs` in `policy.yaml` is real data, echoed as a comment into
  `squid.conf` for audit purposes, but the actually-enforced boundary is
  `(host, port)` — this is stated explicitly in `security/README.md` rather
  than glossed over.
- When squid denies a `CONNECT`, curl reports **exit 7 ("CONNECT tunnel
  failed, response 403")**. Verified directly with `curl -v`:
  ```
  > CONNECT example.com:443 HTTP/1.1
  < HTTP/1.1 403 Forbidden
  < Server: squid
  < X-Squid-Error: ERR_ACCESS_DENIED 0
  * CONNECT tunnel failed, response 403
  ```
  Because the tunnel never opens, curl's `-w '%{http_code}'` (which reports
  the *tunneled* request's status) reads `000` for a blocked host — a
  potential false negative if you only look at `%{http_code}`. The correct
  signal is `-w '%{http_code}'`'s sibling `%{http_connect}`, which reports the
  CONNECT response itself: `200` = tunnel opened (allowed), `403` = squid
  denied it (blocked). `demo-403.sh` keys its verdict on `%{http_connect}`,
  which I verified against squid's raw response headers above before trusting
  it as the demo's signal — this was iterated, not assumed.

## Verification — actually run, not "should work"

Ran `bash /opt/settle/scripts/demo-403.sh` three consecutive times (idempotency
check — each run does `python3 generate-squid-conf.py` +
`docker compose up -d --force-recreate settle-proxy` + `up -d settle-agent`).
All three runs produced identical verdicts. Clean output of the final run
(ANSI bold codes stripped for readability):

```
------------------------------------------------------------
SETTLE SANDBOX DEMO — egress allowlist (RISKS.md R1 fallback for NemoClaw)
Source of truth: /opt/settle/policy.yaml
------------------------------------------------------------

[1/5] Regenerating squid.conf from policy.yaml ...
wrote /opt/settle/security/squid.conf from /opt/settle/policy.yaml

[2/5] Bringing up settle-sandbox (idempotent: create-if-missing, recreate proxy so config is fresh) ...
      waiting for squid to accept connections ...

[3/5] ALLOWED host through settle-proxy: https://api.stripe.com/
------------------------------------------------------------
ALLOWED  ✅  api.stripe.com -> tunnel opened (CONNECT 200), upstream responded HTTP 404
------------------------------------------------------------

[4/5] BLOCKED (non-allowlisted) host through settle-proxy: https://example.com/
------------------------------------------------------------
BLOCKED  ⛔  example.com -> 403
------------------------------------------------------------

[5/5] Bonus — direct egress bypass (no proxy) from settle-agent, should have NO route out:
------------------------------------------------------------
BYPASS BLOCKED  ⛔  direct egress from settle-agent -> no route (settle-sandbox network is internal:true)
------------------------------------------------------------

Proof — squid access.log (last 5 lines, real allow/deny decisions, not just this script's claims):
1782875394.335      0 172.19.0.3 TCP_DENIED/403 3348 CONNECT example.com:443 - HIER_NONE/- text/html
1782875472.274     76 172.19.0.3 TCP_TUNNEL/200 6666 CONNECT api.stripe.com:443 - HIER_DIRECT/198.202.176.101 -
1782875472.379      0 172.19.0.3 TCP_DENIED/403 3348 CONNECT example.com:443 - HIER_NONE/- text/html
1782875631.744     79 172.19.0.3 TCP_TUNNEL/200 6666 CONNECT api.stripe.com:443 - HIER_DIRECT/198.137.150.21 -
1782875631.854      0 172.19.0.3 TCP_DENIED/403 3348 CONNECT example.com:443 - HIER_NONE/- text/html
```

Additional manual checks performed during build (not just the script):
- `api.openai.com` (a second non-allowlisted host, chosen because it's the
  most "plausible sounding" host a judge might expect to be allowed but
  isn't) also verified blocked: `TCP_DENIED/403 ... CONNECT api.openai.com:443`.
- Direct-egress bypass root cause confirmed, not just observed as a timeout:
  `docker exec settle-agent ip route` shows only `172.19.0.0/16 dev eth0`
  (the internal subnet) — **no default gateway at all**. DNS resolution also
  fails (`SERVFAIL` from the embedded resolver at 127.0.0.11), because the
  internal network has no path to reach any upstream DNS either. This isn't
  squid blocking it — it's Docker's `internal: true` network flag denying a
  route at the kernel/bridge level, a second independent layer under the
  proxy's application-layer allowlist.
- `infra-postgres-1` confirmed still `Up ... (healthy)` after all of the
  above; `docker network ls` shows `settle-sandbox` / `settle-egress`
  alongside the pre-existing `bridge` / `host` / `infra_default` / `none`
  with no overlap or collision.

## Caveats — stated plainly, not hidden

1. **`api.stripe.com` returns HTTP 404 in the demo, not 200/401.** The script
   hits `https://api.stripe.com/` (root path) with no auth. Stripe's real API
   returns 404 for an unrecognized route at the root — that is a genuine
   response from Stripe's real servers, which is exactly what proves the
   tunnel is real (a stub/mock would need to be pointed at deliberately; a
   403/timeout would mean the allowlist itself is broken). On camera, narrate
   this as "a real round-trip to Stripe's servers" rather than implying it's
   a successful authenticated call — no Stripe credentials were used or
   needed for this demo, by design (proving network reachability, not API
   auth).
2. **`credentials.broker: true` and `observability.atif: true` in
   `policy.yaml` are declared intent, not implemented.** No credential
   injection happens at the proxy in this fallback (there's nothing to
   inject — the demo doesn't call APIs with real secrets). Observability is
   real but minimal: squid's own `access.log`, not a NeMo Relay/ATIF
   pipeline. This is the same honesty RISKS.md itself asks for ("narrar
   honesto") and is spelled out in `security/README.md`'s "Honest
   limitations" section — say it on camera if asked, don't wait to be
   caught.
3. **Verb-level (`GET`/`POST`) enforcement does not exist for HTTPS hosts.**
   Structural property of TLS through a forward proxy (see above), not a bug
   to fix later. `policy.yaml`'s `verbs` field is preserved/parsed/documented
   but not enforced beyond being recorded in `squid.conf` comments.
4. **`policy.yaml`'s `allow` entries had to be rewritten as YAML flow-maps**
   to be valid/parseable (see above) — functionally identical to the
   SETUP.md sketch, syntactically corrected.
5. `settle-proxy` is left running after the demo (per instructions: "leave
   `demo-403.sh` runnable ... or leave settle-proxy up"). It auto-restarts
   (`restart: unless-stopped`) and re-running `demo-403.sh` at any point
   before/during/after camera time is safe and idempotent.

## Exact command for camera

```bash
bash /opt/settle/scripts/demo-403.sh
```

Optional args to swap hosts without editing the script:
`bash /opt/settle/scripts/demo-403.sh <allowed-host> <blocked-host>`
(defaults: `api.stripe.com` / `example.com`).
