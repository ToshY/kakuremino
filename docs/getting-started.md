# Getting Started

## Run the server

```shell
docker run --rm -p 8000:8000 ghcr.io/toshy/kakuremino:1
```

Without a config file, every request goes through Firefox impersonation first, and Chrome impersonation when
Firefox's response looks blocked; see [Configuration](configuration.md) to change that.

!!! info "API reference"

    - **On your running server:** the interactive API docs at `http://localhost:8000/api/v1/docs`, and the
      OpenAPI document at `http://localhost:8000/api/v1/openapi.json`.
    - **Without running it:** the [OpenAPI document](openapi.json) on this site, for the version these docs
      describe.

## Environment variables

| Variable | Description |
|---|---|
| `KAKUREMINO_CONFIG` | Path to a `.toml`, `.yaml` or `.yml` [config file](configuration.md). |
| `KAKUREMINO_<SETTING>__<KEY>` | Any setting, instead of or on top of the config file; see [Environment variables](configuration.md#environment-variables). |
| `KAKUREMINO_LOG_FORMAT` | `json` (default): one JSON object per line. `text`: readable lines. See [Logging](#logging). |
| `KAKUREMINO_LOG_LEVEL` | `INFO` (default), or `DEBUG`, `WARNING`, `ERROR`. |
| `KAKUREMINO_API_KEYS` | Comma-separated API keys. When set, fetching (through the API, the FlareSolverr API or the forward proxy), `/engines`, `/engines/health`, `/hosts`, `/metrics` and `/proxies` require one; `/health`, `/ca.pem` and the API docs don't. See [API keys](#api-keys). |

```shell
docker run --rm -p 8000:8000 \
  -v ./kakuremino.toml:/config/kakuremino.toml:ro \
  -e KAKUREMINO_CONFIG=/config/kakuremino.toml \
  -e KAKUREMINO_API_KEYS=<YOUR_API_KEY> \
  ghcr.io/toshy/kakuremino:1
```

## API keys

A key may contain only letters, digits, `-` and `_`, because keys end up in URLs: in the FlareSolverr API's
path and in proxy URLs. It must be at least 32 characters long: nothing limits how often a key may be tried,
so its length is what keeps it from being guessed. Kakuremino refuses to start with any other key (spaces
around a key are ignored). Make keys random, for example with one of these:

```shell
openssl rand -hex 32
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

How a client sends its key:

| Where | How |
|---|---|
| REST API (`/api/v1/...`) | The header `Authorization: Bearer <key>`. There is no username. |
| [FlareSolverr API](flaresolverr.md) | In the path: `/flaresolverr/<key>/v1`, because FlareSolverr clients can't send headers. |
| [Forward proxy](forward-proxy.md#authentication) | As the password of proxy authentication: `http://<name>:<key>@kakuremino:8080`. Proxy authentication always has a username, but Kakuremino ignores it, so use any name, such as the app's. |

With several keys (`KAKUREMINO_API_KEYS=<KEY_FOR_MEALIE>,<KEY_FOR_SCRIPTS>`) each client can have its own,
and you can replace one without touching the others.

Without keys, the API is open to anything that can reach it, and that includes web pages: a page open in a
browser on the same network can send requests to Kakuremino's address (`localhost` or a LAN address) and read
the answers. Set keys whenever a browser shares that network.

## Endpoints

### `POST /api/v1/fetch`

Fetches a URL and returns the result as JSON, including every engine that was tried.

```shell
curl -X POST http://localhost:8000/api/v1/fetch \
  -H 'Content-Type: application/json' \
  -d '{"url": "https://www.allrecipes.com/"}'
```

| Field | Default | Description |
|---|---|---|
| `url` | required | `http` or `https` URL to fetch. |
| `method` | `GET` | HTTP method. |
| `headers` | `{}` | Request headers. Engines that impersonate a browser replace browser-identifying headers (`User-Agent`, `Accept*`, `Sec-CH-*`, `Sec-Fetch-*`) with their own. |
| `body` | none | Request body. |
| `timeout` | `30` | Seconds per attempt (max `300`). |
| `follow_redirects` | `true` | Follow up to 10 redirects. |
| `engines` | none | Engine names to try, in this order, instead of the matching [route](configuration.md#routes)'s chain, such as `["firefox_go"]` for a site you know needs it. Unknown names get `422`. |

```json
{
  "url": "https://www.allrecipes.com/",
  "status": 200,
  "headers": {"content-type": "text/html; charset=utf-8", "...": "..."},
  "body": "<!DOCTYPE html>...",
  "body_encoding": "text",
  "cookies": [],
  "engine": "firefox",
  "blocked": null,
  "attempts": [
    {"engine": "firefox", "elapsed_ms": 409, "status": 200, "blocked": null, "error": null, "proxy": null, "retry": 0}
  ]
}
```

- `body_encoding` is `text` for text, JSON, XML and JavaScript responses, otherwise `base64`.
- `cookies` lists each `Set-Cookie` header on its own; `headers` joins them, and cookie dates contain commas.
- `blocked` says why the final response still looks blocked, or is `null`.
- Errors: `403` when the target or host isn't allowed, `502` when the host can't be resolved or every
  engine failed (the `detail` lists the attempts), `401` for a missing or wrong API key.

### `GET /api/v1/fetch?url=<url>`

Fetches a URL with `GET` and returns the target's response as-is: its status, body and content type. The
`X-Kakuremino-Engine` header names the engine that answered, and `X-Kakuremino-Attempts` lists every attempt.
Add `&engine=<name>` (repeatable, in order) to choose the engines instead of the route, as `engines` does
above.

```shell
curl -i --get --data-urlencode 'url=https://www.allrecipes.com/search?q=pasta+bake&page=2' \
  http://localhost:8000/api/v1/fetch
```

The target URL travels in the `url` query parameter, so it must be percent-encoded when it contains
characters such as `?`, `&`, `#`, `+` or `%`: otherwise `&page=2` would end the parameter and `+` would turn
into a space. `curl --data-urlencode` does that for you; when you put the URL in a link or an address bar
yourself, encode it first (for example with `encodeURIComponent` or `urllib.parse.quote(url, safe="")`).

### `POST /api/v1/probe`

Tries each engine on its own on a URL, plus a few fingerprints the config doesn't have, and suggests a route
for the host; [Finding the engine for a site](configuration.md#finding-the-engine-for-a-site) explains the
results.

```shell
curl -X POST http://localhost:8000/api/v1/probe \
  -H 'Content-Type: application/json' \
  -d '{"url": "https://recipecenter.stopandshop.com/recipes/93823/baked-macaroni-chicken-and-spinach-casserole"}'
```

| Field | Default | Description |
|---|---|---|
| `url` | required | The page to try. |
| `configured_only` | `false` | Only the configured engines, without the extra fingerprints. |
| `all` | `false` | Also try browser engines when another engine got through. |
| `format` | `toml` | Format of the suggested config: `toml` or `yaml`. |

The answer holds each engine's result (`through`, `status`, `blocked`, `error`, `elapsed_ms`, every attempt,
and for a page that got through its `title` and `size`), the route that matches the host now and whether its
first engine got through, the `suggested_chain`, and `suggestion`: the route (and the engines it needs) as
config to paste. A probe sends one request per engine, so with a browser engine it can take a minute or two.

### `POST /flaresolverr/v1`

A [FlareSolverr-compatible API](flaresolverr.md), for apps that support FlareSolverr.

### `GET /api/v1/engines`

The configured engines and routes, in the order routes are matched. Secrets are hidden as `***`: settings
named like a secret (`password`, `token`, `api_key`, and also headers such as `Authorization` or `Cookie`),
passwords in URLs (such as a `proxy` with credentials), a user name in a URL without a password (often a
provider's token) and query parameters named like a secret. Requires an API key when keys are configured.

```json
{
  "engines": [
    {"name": "firefox", "type": "curl_cffi", "settings": {"retries": 0, "retry_on": ["error", "rate_limited"], "backoff": 1.0, "impersonate": "firefox", "header_policy": "engine", "verify": true, "proxy": null, "proxy_pool": null, "ja3": null, "akamai": null}},
    {"name": "chrome", "type": "curl_cffi", "settings": {"retries": 0, "retry_on": ["error", "rate_limited"], "backoff": 1.0, "impersonate": "chrome", "header_policy": "engine", "verify": true, "proxy": null, "proxy_pool": null, "ja3": null, "akamai": null}}
  ],
  "routes": [{"hosts": ["*"], "chain": ["firefox", "chrome"]}],
  "proxy_pools": {}
}
```

### `GET /api/v1/engines/health`

Each engine's own health check: whether a [solver](configuration.md#flaresolverr) answers its `/health`
with a success, within 15 seconds. FlareSolverr and TRAWL report their own state there (TRAWL answers `503`
while its browsers start); Byparr loads `https://google.com` in its browser for every check, so it takes a few
seconds and makes a request to Google. curl_cffi engines have nothing of their own to check, so their
`healthy` is `null`. When every challenge page fails with an engine error, look here first.
Requires an API key when keys are configured.

```json
{
  "engines": [
    {"name": "firefox", "healthy": null, "error": null, "elapsed_ms": null},
    {"name": "solver", "healthy": true, "error": null, "elapsed_ms": 4},
    {"name": "trawl", "healthy": false, "error": "http://trawl:8191/health: HTTP 503", "elapsed_ms": 9}
  ]
}
```

A failed check is also logged as a warning. It isn't part of `/api/v1/health`: Kakuremino itself keeps
working while a solver is down, so its container shouldn't count as unhealthy.

### `GET /api/v1/hosts`

What Kakuremino remembers per host: the engine a route with
[`remember`](configuration.md#remembering-what-works) tries first, and the solved challenges a solver with
[`reuse_minutes`](configuration.md#reusing-a-solved-challenge) keeps, with the seconds each has left. Cookie
values and proxy credentials are never shown. Requires an API key when keys are configured.

```json
{
  "remembered": [
    {"host": "www.example.com", "route": 0, "engine": "solver", "seconds_left": 3540}
  ],
  "reusable": [
    {"host": "www.example.com", "engine": "solver", "proxy": null, "cookies": ["cf_clearance", "__cf_bm"], "seconds_left": 1740}
  ]
}
```

`route` is the route's position in `routes`, counted from 0. This state lives in the server's memory, so the
CLI, which starts fresh for every fetch, has no counterpart.

### `GET /api/v1/metrics`

Counters and timings since the start, in [Prometheus](https://prometheus.io/)'s text format, for Prometheus (or
another scraper of that format) to collect, and Grafana to graph. Requires an API key when keys are
configured.

| Metric | Type | Labels |
|---|---|---|
| `kakuremino_fetches_total` | counter | `outcome`: `through`, `blocked` (every engine blocked) or `failed` (no engine answered) |
| `kakuremino_attempts_total` | counter | `engine`, `outcome` (`through`, `blocked`, `error`) and, for `blocked`, the `reason` |
| `kakuremino_attempt_seconds` | histogram | `engine` |
| `kakuremino_remembered_hosts` | gauge | none: hosts with a [remembered](configuration.md#remembering-what-works) engine |
| `kakuremino_reusable_challenges` | gauge | none: hosts with a [kept solved challenge](configuration.md#reusing-a-solved-challenge) |
| `kakuremino_proxies` | gauge | `pool`, `state` (`ok` or `benched`) |
| `kakuremino_engine_busy` | gauge | `engine`: attempts running now, for engines with [`max_concurrent`](configuration.md#parallel-attempts-every-engine) |
| `kakuremino_engine_waiting` | gauge | `engine`: attempts waiting for a free slot, for those engines |
| `kakuremino_info` | gauge | `version` |

A reuse of a solved challenge counts as its own engine, such as `solver (reused)`, as in a fetch's `attempts`.
Labels never hold a host or URL. The counters live in the server's memory, so they start at zero after a
restart (Prometheus handles that), and the CLI has no counterpart.

```text
kakuremino_attempts_total{engine="firefox",outcome="through"} 812
kakuremino_attempts_total{engine="firefox",outcome="blocked",reason="header cf-mitigated: challenge"} 37
kakuremino_attempt_seconds_bucket{engine="solver",le="10"} 7
kakuremino_attempt_seconds_sum{engine="solver"} 112.4
kakuremino_attempt_seconds_count{engine="solver"} 9
```

With API keys, give Prometheus one in its scrape config:

```yaml title="prometheus.yml"
scrape_configs:
  - job_name: kakuremino
    metrics_path: /api/v1/metrics
    authorization:
      credentials: <API_KEY>
    static_configs:
      - targets: ["kakuremino:8000"]
```

### `GET /api/v1/proxies`

The state of every [proxy pool](proxy-pools.md#get-apiv1proxies): which proxies are benched, and why.

### `GET /api/v1/ca.pem`

The [forward proxy](forward-proxy.md)'s CA certificate, for clients that verify HTTPS through it. `404` when
the proxy is disabled.

### `GET /api/v1/health`

Returns the service status and version; never requires an API key.

```json
{"status": "ok", "version": "<VERSION>"}
```

## CLI

The image's entrypoint is the `kakuremino` CLI; `serve` is the default command.

The CLI uses the same request and answer shapes as the API, so everything the API can do, it can do too.

| Command | Description |
|---|---|
| `kakuremino serve [--host 0.0.0.0] [--port 8000]` | Run the API server. |
| `kakuremino fetch <url>` | Fetch one URL with `GET`: the body goes to stdout (or `-o FILE`), the attempts to stderr. |
| `kakuremino fetch --request <JSON\|FILE\|->` | Fetch a full request, exactly as [`POST /api/v1/fetch`](#post-apiv1fetch) takes it (method, headers, body, timeout, `follow_redirects`): as JSON, a file holding it, or `-` for stdin. |
| `kakuremino engines` | Show the engines, routes and proxy pools from the config, as [`GET /api/v1/engines`](#get-apiv1engines) does (secrets hidden). |
| `kakuremino engines --health` | Check each engine, as [`GET /api/v1/engines/health`](#get-apiv1engineshealth) does; exit code `1` when a check fails. |
| `kakuremino probe <url>` | Try each engine on its own and suggest a route, as [`POST /api/v1/probe`](#post-apiv1probe) does: the results go to stderr, the suggested config to stdout. |

Options of `fetch`:

- `--json`: print the same answer as `POST /api/v1/fetch` (status, headers, body, every attempt) instead of
  the body.
- `-e`/`--engine` (repeatable): use those engines instead of the matching route, handy for finding what works
  for a site; the same as the request's `engines` field.
- `--config FILE`: a config file (default: `$KAKUREMINO_CONFIG`, else the built-in defaults); `engines` takes
  it too.

Exit codes: `0` the page got through, `1` the final response still looks blocked, `2` an error (an invalid
request or config, a target that isn't allowed, no route, every engine failed).

```shell
docker run --rm ghcr.io/toshy/kakuremino:1 fetch https://www.allrecipes.com/ > page.html

# A form POST, with the answer as JSON
docker run --rm ghcr.io/toshy/kakuremino:1 fetch --json \
  --request '{"url": "https://www.example.com/search", "method": "POST", "body": "q=pasta",
              "headers": {"Content-Type": "application/x-www-form-urlencoded"}}' | jq '.status, .attempts'
```

Options of `probe`, the same as the fields of `POST /api/v1/probe`:

- `--configured-only`: only the configured engines, without the extra fingerprints.
- `--all`: also try browser engines when another engine got through.
- `--format` (`toml` or `yaml`): the suggested config's format; by default the config file's, else TOML.
- `--json`: print the same answer as `POST /api/v1/probe` instead.

Its exit codes: `0` an engine got through, `1` none did, `2` an error.

```shell
docker compose exec kakuremino kakuremino probe https://www.example.com/recipes/pasta-bake
```

## Logging

Kakuremino logs to stdout, one JSON object per line by default:

- one line per API request (`kakuremino.access`): method, route, status, duration and client address;
- one line per fetch (`kakuremino.core.router`): the target URL, the engine that answered, and every attempt
  with its status, block reason or error;
- one line per [forward proxy](forward-proxy.md) request (`kakuremino.forward_proxy`).

Lines that belong to the same request share a `trace_id`; API responses carry it as the `X-Request-Id`
header.

```json
{"time": "2026-12-11T09:24:13.402+00:00", "level": "INFO", "logger": "kakuremino.core.router", "message": "fetched", "trace_id": "a1babdcf08184e38b04bf73dbd0d1714", "method": "GET", "url": "https://www.allrecipes.com/", "engine": "browser", "status": 200, "blocked": null, "attempts": [{"engine": "browser", "elapsed_ms": 698, "status": 200, "blocked": null, "error": null}]}
```

Request bodies and headers are never logged, and API request lines show the route
(`/flaresolverr/{api_key}/v1`), not the path, so an API key in the path stays out of the logs.

## Safety

Kakuremino only fetches `http` and `https` URLs, and by default refuses hosts that resolve to private,
loopback, link-local or other non-public addresses (such as `127.0.0.1`, `10.0.0.0/8` or the cloud
metadata address `169.254.169.254`). The check runs on every redirect, and the connection is pinned to the
checked address. Host names are read the way browsers and curl read them (decoded, lower-cased, international
names in punycode), so a redirect can't show the check one host and connect to another. Request header names
and values can't hold line breaks, and the engine sets `Content-Length`, `Transfer-Encoding`, `Expect` and
`Host` itself.

Through an upstream proxy (an engine's `proxy`, or a [proxy pool](proxy-pools.md)) of type `http`, `https`
or `socks5h`, the proxy looks up the target's name itself, so the connection can't be pinned to the address
Kakuremino checked. A target whose DNS answer changes between the check and the proxy's own lookup (DNS
rebinding) can then reach what the proxy can reach. For proxies you run yourself, prefer `socks5://`
(Kakuremino looks up the name, and the pin holds), and don't put them in a network with services that
mustn't be reached. Set `allow_private_targets = true` in the [config](configuration.md) to allow such
targets, for example to fetch from services on your own network.

Request and response sizes, the DNS timeout and the number of forward-proxy connections are limited; see
[Limits](configuration.md#limits) for the defaults and how to change them.
