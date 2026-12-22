# Forward proxy

Kakuremino can also run as an HTTP proxy, so any app that supports a proxy (for example `HTTP_PROXY`, or
Mealie's `SCRAPER_PROXY_URL`) sends its requests through Kakuremino's [routes and engines](configuration.md),
including HTTPS requests. It's off by default.

=== "`kakuremino.toml`"

    ```toml
    [proxy]
    enabled = true
    port = 8080                 # default
    ca_dir = "/data/ca"         # optional, see below
    ```

=== "`kakuremino.yaml`"

    ```yaml
    proxy:
      enabled: true
      port: 8080                # default
      ca_dir: /data/ca          # optional, see below
    ```

| Setting | Default | Description |
|---|---|---|
| `enabled` | `false` | Run the proxy. |
| `host` | `0.0.0.0` | Address to listen on. |
| `port` | `8080` | Port to listen on. |
| `ca_dir` | none | Directory for the proxy's CA certificate and key, created on first start. Without it, a new CA is generated on every start. |

## How HTTPS works

For an HTTPS URL the client asks the proxy to open a tunnel (`CONNECT`). Kakuremino doesn't pass the
encrypted tunnel through, because the target would then see the client's own TLS fingerprint, which is
what gets blocked. Instead Kakuremino answers the TLS handshake itself, with a certificate for the target
host signed by its own CA, reads the request and sends it through the engines.

So clients must either **trust Kakuremino's CA** or **not verify certificates**:

- Download the CA certificate from `GET /api/v1/ca.pem` and add it to the client's trusted
  certificates, for example `curl --cacert kakuremino-ca.pem -x http://kakuremino:8080 https://example.com/`. Set
  `ca_dir` (on a volume) so the CA stays the same across restarts. The image runs as user `nobody`, so
  the directory must be writable for it, e.g. a named volume, or a host directory owned by UID 65534.
- Clients that don't verify certificates, such as Mealie's scraper, work without any of this.

Only trust the CA on machines whose traffic should go through Kakuremino: whoever has its key can
impersonate any website to those machines. Keep `ca_dir` private.

## Behaviour

- The proxy speaks HTTP/1.1 to clients; engines pick their own protocol upstream.
- Redirects are passed back to the client, which follows them through the proxy again.
- Responses are sent as the engine received them, decompressed; if every engine is blocked, the client
  gets the last (blocked) response. The `X-Kakuremino-Engine` header names the engine that answered.
- Refused targets get `403`, unreachable ones `502`, with the reason as plain text.
- Bodies are buffered, within the [limits](configuration.md#limits) on request and response size: no
  streaming or WebSockets. Connections over the limits (in total, and per client IP address) get `503`. A
  new connection has 10 seconds to send its first request.

## Authentication

With `KAKUREMINO_API_KEYS` set, the proxy requires an [API key](getting-started.md#api-keys) as the password
of proxy authentication, and answers `407` without one. The username is ignored, so use any name, such as the
app's:

```shell
curl -x http://my-app:<api-key>@kakuremino:8080 --cacert kakuremino-ca.pem https://example.com/
```

## Mealie

Mealie (3.32 and later) can send its scraper through a proxy. Its scraper doesn't verify certificates,
so no CA setup is needed:

```yaml title="compose.yaml"
services:
  mealie:
    image: ghcr.io/mealie-recipes/mealie:v3.33.0
    environment:
      SCRAPER_PROXY_URL: http://kakuremino:8080
      # SCRAPER_PROXY_URL: http://mealie:<api-key>@kakuremino:8080   (with API keys)
      SCRAPER_PROXY_MODE: always   # or `fallback`: only when Mealie's own attempt is blocked
```

With `always`, recipe images go through Kakuremino too. Compared with the
[FlareSolverr API](flaresolverr.md), the proxy also covers images and other requests; use either one, or
both. For Kakuremino's config, see [Recipe managers](configuration.md#recipe-managers-mealie-tandoor).
