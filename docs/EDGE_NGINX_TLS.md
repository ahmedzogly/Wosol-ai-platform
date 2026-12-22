# Edge Nginx TLS certificates

## Local development

From the repository root, generate a self-signed certificate and private key:

```sh
./scripts/gen_dev_certs.sh
```

The script creates `infra/certs/server.crt` and `infra/certs/server.key` for
`localhost` and `127.0.0.1`. The private key is created with mode `600`; the
certificate, key, and PEM files in this directory are excluded from Git. Use
`./scripts/gen_dev_certs.sh --force` only when intentionally replacing the
local pair. Browsers will warn about the self-signed certificate; do not use it
for a public or production endpoint.

The `nginx` service mounts `infra/certs/` read-only at `/etc/nginx/certs/`.
Both files must exist before starting the `enterprise-full` profile.

## Production replacement

1. Obtain the TLS certificate and matching private key from the organization's
   approved PKI/secret-delivery process. Do not generate a self-signed key for
   production and do not commit either file.
2. Install the certificate chain as `infra/certs/server.crt` and its matching
   unencrypted-at-rest service key as `infra/certs/server.key` through the
   deployment secret mechanism. Restrict the key to the deployment identity
   (`0600` on Linux; use an equivalent ACL on Windows). Keep backups and
   rotation material outside this repository.
3. Ensure the certificate SAN matches the deployed public hostname and verify
   the chain and key/certificate pair with the organization's PKI tooling.
4. Before rollout, validate the mounted configuration with `nginx -t`, then
   perform a controlled Nginx reload/redeployment and inspect the served
   certificate and security headers. Never remove Docker volumes as part of
   certificate rotation.
5. Renew and rotate according to organizational policy. Replace the pair
   atomically, validate it, and reload Nginx; retain the previous pair outside
   the Git working tree for rollback.

The edge removes upstream copies of `X-Frame-Options`,
`X-Content-Type-Options`, `Content-Security-Policy`, and `Referrer-Policy`
before adding its own policy, so responses traversing the edge expose one
authoritative set. Direct access to the frontend container continues to use
the frontend's own headers.

## Timeouts and SSE streaming alignment

`infra/nginx/nginx.conf` separates chat/streaming timeouts from standard API
routes to prevent premature `504 Gateway Timeout` responses without leaving
general routes open to slow connection exhaustion:

- **Default routes** (`/healthz`, `/api/`, `/auth/`, `/`): `proxy_connect_timeout 10s`,
  `proxy_send_timeout 60s`, and `proxy_read_timeout 60s`.
- **Chat and SSE routes** (`location = /api/v1/chat` and
  `location /api/v1/chat/stream`): `proxy_read_timeout 150s` and
  `proxy_send_timeout 150s`. This enforces the mandatory invariant:
  `proxy_read_timeout > CHAT_TIMEOUT_S` (the backend clamps `CHAT_TIMEOUT_S` to
  `5..120s`, leaving a `30s` headroom for retrieval and audit persistence).
- **SSE streaming directives** on `/api/v1/chat/stream`: `proxy_buffering off`,
  `proxy_cache off`, `proxy_http_version 1.1`, `proxy_set_header Connection ""`,
  and `add_header X-Accel-Buffering no`. Because defining `add_header` inside a
  `location` block overrides inheritance from `http {}`, the six core security
  headers are explicitly re-declared in that location.

This alignment is enforced automatically by the offline guard test
`backend/tests/e2e/test_nginx_chat_timeout_alignment.py`.
