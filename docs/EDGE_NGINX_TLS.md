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
