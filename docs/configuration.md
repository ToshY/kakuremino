# Configuration

The configuration defines named **engines** and **routes**. It comes from a config file, from
[environment variables](#environment-variables), or both. Point `KAKUREMINO_CONFIG` (or the CLI's
`--config`) at a TOML or YAML file; the format follows the extension (`.toml`, `.yaml` or `.yml`). Both
formats describe the same settings.

Every setting has a default (see [Settings](#settings)); keep secrets such as proxy passwords out of the file
with [secret references](#secret-references).

## Example

=== "`kakuremino.toml`"

    ```toml
    allow_private_targets = false

    [engines.plain]
    type = "curl_cffi"

    [engines.browser]
    type = "curl_cffi"
    impersonate = "chrome"

    # Routes are checked in order; the first match wins.
    [[routes]]
    hosts = ["*.example.com"]
    chain = ["browser"]

    [[routes]]
    hosts = ["*"]
    chain = ["plain", "browser"]
    ```

=== "`kakuremino.yaml`"

    ```yaml
    allow_private_targets: false

    engines:
      plain: { type: curl_cffi }
      browser: { type: curl_cffi, impersonate: chrome }

    # Routes are checked in order; the first match wins.
    routes:
      - hosts: ["*.example.com"]
        chain: [browser]
      - hosts: ["*"]
        chain: [plain, browser]
    ```

## Settings

| Setting | Default | Description |
|---|---|---|
| `engines` | `firefox`, `chrome` (curl_cffi) | Named engines; see [Engines](#engines). |
| `routes` | all hosts → every engine, in order | Which engines are tried for which hosts; see [Routes](#routes). |
| `proxy_pools` | none | Named sets of upstream proxies for engines; see [Proxy pools](proxy-pools.md). |
| `proxy` | disabled | The [forward proxy](forward-proxy.md). |
| `limits` | see [Limits](#limits) | Request size, DNS timeout and forward-proxy connections. |
| `allow_private_targets` | `false` | Allow hosts that resolve to private, loopback or other non-public addresses. |

## Engines

Every engine has a name (its key under `engines`) and a `type`. Three types are built in:

- [curl_cffi](#curl_cffi): browser fingerprints without a browser; fast, and enough for most protected pages.
- [flaresolverr](#flaresolverr): a real browser, through a FlareSolverr-compatible solver; slow, for challenge
  pages.
- [kakuremino](#kakuremino): another Kakuremino, in another network; for sites that block the address this
  one runs from.

[Plugins](plugins.md) can add more. Every engine, whatever its type, also has
[retries](#retries-every-engine), a [response size](#response-size-every-engine) limit and an optional
[limit on parallel attempts](#parallel-attempts-every-engine).

### curl_cffi: browser fingerprints { #curl_cffi }

[curl_cffi](https://github.com/lexiforest/curl_cffi): libcurl, optionally impersonating a browser's TLS and
HTTP/2 fingerprint. Fast (a few hundred milliseconds) and built in.

| Field | Default | Description |
|---|---|---|
| `type` | | `curl_cffi` |
| `impersonate` | none | Browser to impersonate: `chrome`, `firefox`, `safari`, `edge`, `chrome_android`, `safari_ios`, or a versioned target such as `chrome142`. Without it, requests look like plain curl. |
| `header_policy` | `engine` | `engine`: when impersonating, drop the client's browser-identifying headers (`User-Agent`, `Accept*`, `Sec-CH-*`, `Sec-Fetch-*`) so the impersonated browser's own headers are sent; a User-Agent that doesn't match the TLS fingerprint is a common reason for blocks. `passthrough`: send the client's headers unchanged. |
| `ja3` | none | Replace the TLS fingerprint with this [JA3](https://github.com/salesforce/ja3) string; everything else from `impersonate` stays. |
| `akamai` | none | Replace the HTTP/2 fingerprint with this string in [Akamai's format](https://www.blackhat.com/docs/eu-17/materials/eu-17-Shuster-Passive-Fingerprinting-Of-HTTP2-Clients-wp.pdf) (`SETTINGS|WINDOW_UPDATE|PRIORITY|pseudo-header order`, such as `1:65536;2:0;4:6291456;6:262144|15663105|0|m,a,s,p`); everything else from `impersonate` stays. |
| `proxy` | none | Send requests through this proxy: `http://`, `https://`, `socks5://` or `socks5h://`, with optional `user:pass@`. With `socks5h://` the proxy resolves hostnames; with `socks5://` Kakuremino does and connects to the address it checked. |
| `proxy_pool` | none | Use a proxy from this [pool](proxy-pools.md) per request, instead of `proxy`. |
| `verify` | `true` | Verify TLS certificates. Set to `false` for proxies that intercept HTTPS with their own certificate, such as [ja3proxy](https://github.com/LyleMi/ja3proxy). |

### flaresolverr: a real browser { #flaresolverr }

Any [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr)-compatible solver, such as FlareSolverr,
[Byparr](https://github.com/ThePhaseless/Byparr) or [TRAWL](https://github.com/germondai/trawl) (its `/v1`
endpoint). These run a real browser that can solve JavaScript challenges, but take seconds per request, so
put them last in a chain. In the [benchmark](benchmark.md#compared-with-scrapling-and-trawl) (December 2026)
all three got past Cloudflare challenges; only TRAWL also got past DataDome (allegro.pl, ha.com) and Akamai's
block pages. Some solvers report the headers of the challenge page they solved; Kakuremino ignores those
headers and judges the solver's page by its content. Whether each solver is up shows in
[`GET /api/v1/engines/health`](getting-started.md#get-apiv1engineshealth) (or `kakuremino engines --health`).

- **Different browsers:** FlareSolverr drives Chromium (undetected-chromedriver), Byparr a patched Firefox
  ([invisible_playwright](https://github.com/oss-invisible/playwright)), and TRAWL both (Camoufox and Patchright).
  Two solvers of a different lineage in one chain are real redundancy: a protection that recognises one
  browser doesn't necessarily recognise the other.
- **Byparr's own requests:** its `/health` loads `https://google.com` in its browser, and its browser fetches a
  file from GitHub every time it starts, which can't be turned off (according to an
  [analysis of its source](https://github.com/pim97/anti-detect-browser-tools-tech-comparison), November
  2026). Keep that in mind when every outgoing request matters.

| Field | Default | Description |
|---|---|---|
| `type` | | `flaresolverr` |
| `url` | | Base URL of the solver, e.g. `http://flaresolverr:8191`. |
| `timeout` | `60` | Seconds the solver may take per request. |
| `proxy` | none | Proxy for the solver's browser: `http://`, `socks4://` or `socks5://`. FlareSolverr doesn't accept credentials per request; for a proxy that needs them, set `PROXY_URL`, `PROXY_USERNAME` and `PROXY_PASSWORD` on the FlareSolverr container instead. |
| `proxy_pool` | none | Use a proxy from this [pool](proxy-pools.md) per request, instead of `proxy`; the same rules apply to its proxies. |
| `reuse_minutes` | `30` | Reuse a solved challenge with curl_cffi for this long (0–1440 minutes; `0` switches it off); see [Reusing a solved challenge](#reusing-a-solved-challenge). |

Solvers only support `GET` and form `POST` requests, and they follow redirects inside the browser, so
only the first URL passes Kakuremino's [safety check](getting-started.md#safety). Their response is the page
as rendered by the browser. When the solver returns its browser's own error page ("This site can't be
reached"), that counts as the engine failing, with the browser's error code, so the next engine gets its turn.

#### Reusing a solved challenge

A solver takes seconds to minutes per page. After it got past a challenge, the site has handed out a cookie
(such as Cloudflare's `cf_clearance`) that lets later requests through, if they come with the same User-Agent
and from the same IP address. So Kakuremino keeps the solver's cookies and User-Agent per host, for
`reuse_minutes` (30 unless set), and tries them first on the next request, with curl_cffi: about a second
instead of a browser. Set another number of minutes per solver, or `0` to switch it off:

=== "`kakuremino.toml`"

    ```toml
    [engines]
    firefox = { type = "curl_cffi", impersonate = "firefox" }
    solver = { type = "flaresolverr", url = "http://flaresolverr:8191", reuse_minutes = 60 }

    [[routes]]
    hosts = ["*"]
    chain = ["firefox", "solver"]
    ```

=== "`kakuremino.yaml`"

    ```yaml
    engines:
      firefox: { type: curl_cffi, impersonate: firefox }
      solver: { type: flaresolverr, url: "http://flaresolverr:8191", reuse_minutes: 60 }

    routes:
      - hosts: ["*"]
        chain: [firefox, solver]
    ```

- **Through the same exit:** the reuse goes through the proxy the solver used (or none), so the site sees the
  same IP address, also with a rotating [pool](proxy-pools.md).
- **When it no longer works,** the reuse attempt is blocked: the cookies are dropped and the chain runs as
  usual, so the solver solves again and its new cookies are kept. The response's `attempts` show the reuse
  as the solver's name with `(reused)`.
- **`reuse_minutes`** caps how long cookies are kept, since a clearance cookie's own expiry (often a year)
  says little about how long the site honours it (Cloudflare's default is 30 minutes). Pick it per site's
  needs; a blocked reuse costs about a second.
- Only for requests that are safe to send twice (`GET`, `HEAD`, and so on): after a blocked reuse, the solver
  sends the request again. Cookie values are never logged; at most 10,000 hosts are kept, in memory.
- **Shared by every caller:** a kept challenge is used for any request to that host, whichever app or API key
  sent it. So Kakuremino only keeps a solve that holds nobody's own state: a `GET` or `HEAD` that came
  without cookies of its own, and that ended on the host it asked for. What a `POST` (such as a login) gets
  back stays with that request.
- **Parallel requests share one solve:** while the solver works on a host, other requests for that host that
  reach the solver wait for it, then try the challenge it just solved. Only when that doesn't get through
  (or the solve failed) does the next one solve again. A request waits at most the solver's `timeout`; after
  that its attempt fails with "waited N s for another request's solve of this host" and the chain goes on.
  Requests for other hosts don't wait. In a test in December 2026, 10 parallel requests for one
  Cloudflare-protected site took 115 seconds with 10 solves side by side, and 14 seconds with one solve and 9
  reuses.
- On by default. In a test in December 2026 the reuse got through on Cloudflare-protected sites with the
  cookies and User-Agent of both FlareSolverr and Byparr.
- [`GET /api/v1/hosts`](getting-started.md#get-apiv1hosts) lists the kept challenges (cookie names, never their
  values) and how long each has left.

#### Example: TRAWL as the last engine

[TRAWL](https://github.com/germondai/trawl) runs as its own container, under its own license (AGPL-3.0), and
Kakuremino uses its FlareSolverr-compatible endpoint. It only starts its browser when the cheap fingerprints
before it fail:

```yaml title="compose.yaml"
services:
  trawl:
    image: ghcr.io/germondai/trawl:2.0.0
    shm_size: 2gb
    environment:
      SESSION_CACHE_DRIVER: memory
      BROWSER_POOL_SIZE: "1"
      BROWSER_VIRTUAL_DISPLAY: "true"   # a virtual display; TRAWL needs it for DataDome sites
```

=== "`kakuremino.toml`"

    ```toml
    [engines]
    firefox = { type = "curl_cffi", impersonate = "firefox" }
    chrome = { type = "curl_cffi", impersonate = "chrome" }
    trawl = { type = "flaresolverr", url = "http://trawl:8191", timeout = 120 }

    [[routes]]
    hosts = ["*"]
    chain = ["firefox", "chrome", "trawl"]
    ```

=== "`kakuremino.yaml`"

    ```yaml
    engines:
      firefox: { type: curl_cffi, impersonate: firefox }
      chrome: { type: curl_cffi, impersonate: chrome }
      trawl: { type: flaresolverr, url: "http://trawl:8191", timeout: 120 }

    routes:
      - hosts: ["*"]
        chain: [firefox, chrome, trawl]
    ```

- **`timeout: 120`:** TRAWL took up to about two minutes on hard pages in the benchmark; with the default of
  60 seconds such a request is cut off.
- `GET` and form `POST` requests both work through TRAWL.
- TRAWL solves CAPTCHAs on pages by default; see its documentation for its settings.

### kakuremino: another Kakuremino { #kakuremino }

Hands the request to another Kakuremino over its API (`POST /api/v1/fetch`), which fetches it with its own
engines and routes, from its own address. Some sites block the address Kakuremino runs from whatever the
engine, a real browser included: `kakuremino probe` shows every engine blocked, or a browser engine "through"
with a small page titled like "Access blocked". A second Kakuremino in another network can get through there;
send only those sites to it.

| Field | Default | Description |
|---|---|---|
| `type` | | `kakuremino` |
| `url` | | Base URL of the other Kakuremino, such as `https://kakuremino.example.net`. |
| `api_key` | none | One of the other Kakuremino's [API keys](getting-started.md#api-keys). Use an `https://` URL when it crosses the internet, or the key travels readable. |
| `timeout` | `120` | Seconds the other Kakuremino may take per request, its whole chain included. |

- **The answer comes back as it is:** status, headers, cookies and body, images and other binary content
  included. This Kakuremino judges it with its own block detection, like any engine's answer.
- **Redirects:** the other Kakuremino follows them and checks every hop with its own
  [safety check](getting-started.md#safety); this one checks the first URL.
- **Every method,** with a text body (the API takes the body as a JSON string); a binary request body counts as
  the engine failing.
- **Health:** [`kakuremino engines --health`](getting-started.md#get-apiv1engineshealth) checks that the other
  Kakuremino answers and accepts the key.
- **Versions:** the other one may run any version; from 1.1.0 on it sends each cookie on its own, before that
  the cookies don't come back.

=== "`kakuremino.toml`"

    ```toml
    [engines]
    firefox = { type = "curl_cffi", impersonate = "firefox" }
    chrome = { type = "curl_cffi", impersonate = "chrome" }
    elsewhere = { type = "kakuremino", url = "https://kakuremino.example.net", api_key = "env://ELSEWHERE_API_KEY" }

    # In front of the general route ("*"): routes are matched in order.
    [[routes]]
    hosts = ["www.example.com"]
    chain = ["elsewhere"]

    [[routes]]
    hosts = ["*"]
    chain = ["firefox", "chrome"]
    ```

=== "`kakuremino.yaml`"

    ```yaml
    engines:
      firefox: { type: curl_cffi, impersonate: firefox }
      chrome: { type: curl_cffi, impersonate: chrome }
      elsewhere: { type: kakuremino, url: "https://kakuremino.example.net", api_key: "env://ELSEWHERE_API_KEY" }

    routes:
      # In front of the general route ("*"): routes are matched in order.
      - hosts: ["www.example.com"]
        chain: [elsewhere]
      - hosts: ["*"]
        chain: [firefox, chrome]
    ```

`env://ELSEWHERE_API_KEY` reads the key from an environment variable, so it isn't in the file
(see [Secret references](#secret-references)).

#### Example: on bunny.net Magic Containers

[Magic Containers](https://bunny.net/magic-containers/?ref=pji59zr7a4 "Referral link") by [bunny.net](https://bunny.net?ref=pji59zr7a4 "Referral link")
run a container in the regions you pick and give it an HTTPS address, which is all the other Kakuremino needs. In a test that led to this
engine, a recipe site behind Akamai blocked a server's address for every engine, a real browser included; from
a Magic Container in the same country, Firefox's fingerprint got the page.

Create an app with one container:

| Setting | Value |
|---|---|
| Image | `ghcr.io/toshy/kakuremino` (public on GitHub's registry), tag `1` |
| Endpoints | One **CDN** endpoint on port `8000`, the API. Remove the endpoint on `8080` bunny.net adds from the image: that's the forward proxy, which is off without a config. No Anycast IP needed. |
| Persistent volumes | none |
| Environment variables | Keep `SSL_CERT_FILE` and `PYTHONUNBUFFERED`, which come from the image (without `SSL_CERT_FILE`, HTTPS fails). Add `KAKUREMINO_API_KEYS` with a key of at least 32 characters, such as from `openssl rand -hex 32`: the endpoint is public. |
| Region | One region, near the sites it's for |

Without a config file it uses the built-in engines (curl_cffi with Firefox's fingerprint, then Chrome's).
Before pointing an engine at it, check that its address gets through to the site, with its own probe:

```shell
curl -s https://<NAME>.b-cdn.net/api/v1/health
curl -s -H "Authorization: Bearer <API_KEY>" -H "Content-Type: application/json" \
  -d '{"url": "https://www.example.com/page"}' https://<NAME>.b-cdn.net/api/v1/probe
```

Then use `https://<NAME>.b-cdn.net` as `url` of a `kakuremino` engine, with the key as `api_key`, as in the
example above. Magic Containers run `linux/amd64` images only, which Kakuremino's image has. bunny.net's
documentation doesn't say whether a container's outgoing address stays the same over time; when a site starts
failing again, run the probe above first.

### Retries (every engine)

By default an engine is tried once, and a failure or block moves on to the next engine in the chain. These
settings, available on every engine type, try the same engine again first:

| Field | Default | Description |
|---|---|---|
| `retries` | `0` | Extra tries (at most 5) before the next engine. |
| `retry_on` | `[error, rate_limited]` | What to retry: `error` (no response: connection error, timeout), `rate_limited` (`429`, or `503` with a `Retry-After` header), `blocked` (any other blocked response, useful with a [proxy pool](proxy-pools.md), where a retry uses another IP). |
| `backoff` | `1.0` | Seconds before the first retry, doubling for each further retry (±20 % jitter). A `Retry-After` header from the site wins. Delays are capped at 30 seconds. |

=== "`kakuremino.toml`"

    ```toml
    [engines.browser]
    type = "curl_cffi"
    impersonate = "chrome"
    retries = 2
    ```

=== "`kakuremino.yaml`"

    ```yaml
    engines:
      browser:
        type: curl_cffi
        impersonate: chrome
        retries: 2
    ```

- Only requests that are safe to send twice are retried (`GET`, `HEAD`, `OPTIONS`, `PUT`, `DELETE`); a
  `POST` isn't, because the first one may already have reached the site.
- Every try is listed in the response's `attempts`, with its `retry` number (`0` for the first try).
- Retries add up: with `retries: 2` and a 30 s timeout, one engine can take over 90 seconds. Clients give
  up on their own schedule, e.g. Mealie waits 60 seconds for a FlareSolverr answer by default.

### Response size (every engine)

| Field | Default | Description |
|---|---|---|
| `max_response_mb` | `64` | Largest response (1–4096 MB, where 1 MB = 1024 × 1024 bytes) the engine downloads; a larger transfer is stopped and counts as that engine failing. |

Per engine, so one engine (say, for images or files through the [forward proxy](forward-proxy.md)) can allow
more than the rest.

### Parallel attempts (every engine)

| Field | Default | Description |
|---|---|---|
| `max_concurrent` | `2` for `flaresolverr` engines, none for others | Most attempts of this engine at a time (0–100); `0` or none means no limit. |

A solver runs a browser per request, and every page it opens in parallel costs memory and makes each solve
slower: in a test in December 2026, one FlareSolverr solving 10 pages at once took 73 to 112 seconds per page,
against 13 seconds for one page alone; two at a time took 79 seconds for all 10, with half the memory.
`max_concurrent` keeps an engine within what its machine can handle: `2` for solvers unless set, no limit for
curl_cffi and plugins.

=== "`kakuremino.toml`"

    ```toml
    [engines]
    firefox = { type = "curl_cffi", impersonate = "firefox" }
    solver = { type = "flaresolverr", url = "http://flaresolverr:8191", max_concurrent = 4 }

    [[routes]]
    hosts = ["*"]
    chain = ["firefox", "solver"]
    ```

=== "`kakuremino.yaml`"

    ```yaml
    engines:
      firefox: { type: curl_cffi, impersonate: firefox }
      solver: { type: flaresolverr, url: "http://flaresolverr:8191", max_concurrent: 4 }

    routes:
      - hosts: ["*"]
        chain: [firefox, solver]
    ```

- **Where to start:** the default `2` suits FlareSolverr on a small machine (it opens a browser per request);
  raise it where there is memory to spare, and for TRAWL use its `BROWSER_POOL_SIZE`. `0` removes the limit.
- **Waiting:** an attempt waits for a free slot at most the engine's `timeout` (solvers), or the request's
  `timeout` (curl_cffi). After that it fails with "all N slots busy for N s", isn't retried, and the next
  engine in the chain gets its turn, as when the engine is down.
- **Retries** take a slot per try and give it back while they wait before the next try.
- The limit counts every attempt of the engine: fetches, the [FlareSolverr API](flaresolverr.md), the
  [forward proxy](forward-proxy.md) and [`probe`](#finding-the-engine-for-a-site). Kept challenges reused
  with curl_cffi don't count.
- The [metrics](getting-started.md#get-apiv1metrics) show the attempts running and waiting, per engine with a
  limit.

## Routes

| Field | Default | Description |
|---|---|---|
| `hosts` | required | Host patterns with `*` wildcards, matched case-insensitively. `*.example.com` matches `www.example.com` but not `example.com`; add both if needed. |
| `chain` | required | Engine names, tried in order. |
| `remember` | `true` | Try the engine that last got through for a host first. See [Remembering what works](#remembering-what-works). |
| `remember_minutes` | `60` | How long an engine stays remembered (1–1440), counted from when it was remembered. |

The first route whose `hosts` match is used. A request for a host that matches no route is refused with
`403`, so end with a `"*"` route to cover every other host. A request that names its own engines (the API's
`engines` field, `kakuremino fetch --engine`) skips the routes.

Without any `routes`, there is one route for every host that tries all engines in the order they're defined
(with the built-in engines: `firefox`, then `chrome`). An explicitly empty list (`routes = []`) means no
routes: every request is refused.

Each engine in the chain is tried until one returns a response that doesn't look blocked. A response looks
blocked when it has status `401`, `402`, `403`, `429`, `503` or `468` (SafeLine WAF's), Cloudflare's
`cf-mitigated: challenge` header, AWS WAF's `x-amzn-waf-action: challenge` or `captcha` header (its challenge
comes with status `202`), or a known challenge or block page (Cloudflare, Akamai, DataDome, PerimeterX, AWS
WAF, Imperva Incapsula, SafeLine, Tencent WAF, ozon.ru's), even when it comes with status `200`. If every engine is blocked,
the last response is returned; if no engine got a response at all, the request fails with `502`.

### Remembering what works

A route remembers per host which engine got through, and tries that engine first next time; then the rest of
the chain in its usual order. That spares the blocked attempts in front of it, and
follows a site whose rules change: one that lets Chrome through in the morning and only Go's TLS fingerprint
in the afternoon is handled without a route of its own.

=== "`kakuremino.toml`"

    ```toml
    [engines]
    firefox = { type = "curl_cffi", impersonate = "firefox" }
    chrome = { type = "curl_cffi", impersonate = "chrome" }
    mobile = { type = "curl_cffi", impersonate = "chrome_android" }
    firefox_go = { type = "curl_cffi", impersonate = "firefox", ja3 = "771,49195-49199-49196-49200-52393-52392-49161-49171-49162-49172-4865-4866-4867,0-11-65281-23-18-5-10-13-16-43-51,4588-29-23-24-25,0" }

    [[routes]]
    hosts = ["*"]
    chain = ["firefox", "chrome", "firefox_go", "mobile"]
    remember_minutes = 30   # 60 unless set: try the usual order again this long after remembering
    ```

=== "`kakuremino.yaml`"

    ```yaml
    engines:
      firefox: { type: curl_cffi, impersonate: firefox }
      chrome: { type: curl_cffi, impersonate: chrome }
      mobile: { type: curl_cffi, impersonate: chrome_android }
      firefox_go: { type: curl_cffi, impersonate: firefox, ja3: "771,49195-49199-49196-49200-52393-52392-49161-49171-49162-49172-4865-4866-4867,0-11-65281-23-18-5-10-13-16-43-51,4588-29-23-24-25,0" }

    routes:
      - hosts: ["*"]
        chain: [firefox, chrome, firefox_go, mobile]
        remember_minutes: 30   # 60 unless set: try the usual order again this long after remembering
    ```

- **Per route and exact host:** `www.example.com` and `static.example.com` are remembered separately.
- **A remembered engine that's blocked or fails is forgotten**, and the chain goes on in its usual order.
- **`remember_minutes` counts from when the engine was remembered**, not from its last success. Afterwards the
  chain's usual order gets a turn again, so a slow engine such as a browser solver doesn't stay first once a
  fingerprint works again.
- The memory is kept in memory, for at most 10,000 hosts (about 3 MB; beyond that, the host unused for the
  longest is forgotten), and starts empty after a restart. An explicit chain
  (`kakuremino fetch --engine`) neither uses nor changes it. The response's `attempts` show the order tried.
- It's on by default; `remember = false` keeps a route to the order it's written in, every time. A fingerprint
  that one site needs can be blocked on others; in a remembering chain that only costs one blocked attempt per
  host and period.
- [`GET /api/v1/hosts`](getting-started.md#get-apiv1hosts) lists what is remembered, per route and host.

## Limits

| Field | Default | Description |
|---|---|---|
| `request_body_mb` | `16` | Largest request body (1–1024 MB) the API (`POST /api/v1/fetch`, the FlareSolverr API) and the forward proxy accept; larger gets `413`. |
| `dns_timeout_seconds` | `10` | How long a target's DNS lookup may take (1–120 s); no answer counts as unresolvable. |
| `proxy_connections` | `256` | Open [forward proxy](forward-proxy.md) client connections at most (1–10,000); more get `503`. |
| `proxy_connections_per_client` | `32` | Open forward proxy connections per client IP address at most (1–10,000); more get `503`. Keeps one client, with or without a key, from taking every connection. |

Sizes are in MB, where 1 MB = 1024 × 1024 bytes. The size of the responses an engine downloads is a
setting of each engine: [`max_response_mb`](#response-size-every-engine).

=== "`kakuremino.toml`"

    ```toml
    [limits]
    request_body_mb = 64
    dns_timeout_seconds = 20
    ```

=== "`kakuremino.yaml`"

    ```yaml
    limits:
      request_body_mb: 64
      dns_timeout_seconds: 20
    ```

## Environment variables

Every setting can also be given as an environment variable, so a Compose file can hold the whole
configuration without a mounted config file. The name is `KAKUREMINO_` followed by the setting's path,
with `__` between levels:

```yaml title="compose.yaml"
services:
  kakuremino:
    image: ghcr.io/toshy/kakuremino:1
    environment:
      KAKUREMINO_PROXY__ENABLED: "true"
      KAKUREMINO_ENGINES__BROWSER__TYPE: curl_cffi
      KAKUREMINO_ENGINES__BROWSER__IMPERSONATE: chrome
      KAKUREMINO_ENGINES__AKAMAI__TYPE: curl_cffi
      KAKUREMINO_ENGINES__AKAMAI__IMPERSONATE: firefox
      KAKUREMINO_ROUTES__0__HOSTS__0: "*.example.com"
      KAKUREMINO_ROUTES__0__CHAIN__0: akamai
      KAKUREMINO_ROUTES__1__HOSTS__0: "*"
      KAKUREMINO_ROUTES__1__CHAIN__0: browser
```

A list can also be given as one JSON value instead, as can a map:

```yaml
      KAKUREMINO_ROUTES: '[{"hosts": ["*.example.com"], "chain": ["akamai"]}, {"hosts": ["*"], "chain": ["browser"]}]'
```

- **Order:** built-in defaults, then the config file, then environment variables. Maps such as `engines`
  are merged key by key, so a variable can change one setting of an engine defined in the file. The built-in
  engines (`firefox` and `chrome`) only apply while no engine is configured: once the file or a variable
  defines one, define every engine the routes use.
- **Values:** a value starting with `[` or `{` is read as JSON, for lists and maps such as `routes` or a
  pool's `sources`. Anything else is text, converted where needed (`"true"`, `"8080"`). An empty variable is
  an empty value, not a missing one, so an empty `type` or `url` stops Kakuremino with an error; to leave a
  setting out, leave its variable out.
- **Lists by index:** a number in the name is a position in a list, counting from 0:
  `KAKUREMINO_ROUTES__1__CHAIN__0` is the first engine of the second route. An index changes that entry
  of the list from the config file (or from a JSON variable), so a variable can change one route; the
  next free index adds an entry, and an index that skips entries is an error. Without such a list, the
  indexes build a new one, which replaces the built-in default. Lists of plain values work the same
  way (`KAKUREMINO_ROUTES__0__HOSTS__0`, `KAKUREMINO_ROUTES__0__HOSTS__1`); values are never split on
  commas.
- **JSON and indexes together:** a whole list or map is applied before the variables for its parts, so
  `KAKUREMINO_ROUTES='[{"hosts": ["*"], "chain": ["firefox"]}]'` with
  `KAKUREMINO_ROUTES__0__CHAIN__0=chrome` changes the JSON's first route. Prefer one form per list, which is easier to read.
- **Names:** environment variable names are upper case and can't contain `-`, so engines and pools set
  this way need names of lowercase letters, digits and `_`, and not only digits: those read as a list
  index.
- **Other variables:** `KAKUREMINO_CONFIG`, `KAKUREMINO_API_KEYS` and `KAKUREMINO_LOG_*` aren't settings,
  and other `KAKUREMINO_<NAME>` variables without `__` are ignored, so you can name your own secrets that way.
  A variable with `__` that doesn't start with a setting (`engines`, `routes`, `proxy`, `proxy_pools`,
  `limits`, `allow_private_targets`) stops Kakuremino with an error, since it's most likely a typo.
- At startup, Kakuremino logs the names of the variables it used, never their values.

### Optional settings in Compose

Compose passes every variable listed under `environment` to the container, empty or not, so a Compose file
shared between setups can't list the parts of an engine or route that only some setups have. Give such
settings as a whole map or list in one variable instead, with a default in Compose, and set it in `.env` only
where it's needed:

```yaml title="compose.yaml"
services:
  kakuremino:
    image: ghcr.io/toshy/kakuremino:1
    environment:
      KAKUREMINO_ENGINES__FIREFOX__TYPE: curl_cffi
      KAKUREMINO_ENGINES__FIREFOX__IMPERSONATE: firefox
      KAKUREMINO_ENGINES__CHROME__TYPE: curl_cffi
      KAKUREMINO_ENGINES__CHROME__IMPERSONATE: chrome
      KAKUREMINO_ENGINES: '${KAKUREMINO_EXTRA_ENGINES:-{}}'
      KAKUREMINO_ROUTES: '${KAKUREMINO_ROUTES:-[{"hosts": ["*"], "chain": ["firefox", "chrome"]}]}'
      ELSEWHERE_API_KEY: ${ELSEWHERE_API_KEY:-}
```

Without anything in `.env`, that's the two engines and one route for every host. A setup that sends one site
to [another Kakuremino](#kakuremino) adds to its `.env`:

```shell
ELSEWHERE_API_KEY="<API_KEY>"
KAKUREMINO_EXTRA_ENGINES='{"elsewhere": {"type": "kakuremino", "url": "https://kakuremino.example.net", "api_key": "env://ELSEWHERE_API_KEY"}}'
KAKUREMINO_ROUTES='[{"hosts": ["www.example.com"], "chain": ["elsewhere"]}, {"hosts": ["*"], "chain": ["firefox", "chrome"]}]'
```

- **Engines are added:** the JSON map is merged with the engines from the separate variables, so `.env` only
  holds the extra ones.
- **Routes are replaced:** the list in `.env` takes the default's place, so it repeats the general route, last,
  since routes are matched in order.
- **Quotes:** keep the single quotes around the JSON, in `compose.yaml` and in `.env`.

### Secret references

Any value, in the config file or the environment, can be a reference instead of the secret itself:

| Value | Replaced by |
|---|---|
| `env://NAME` | The environment variable `NAME`. |
| `file:///run/secrets/name` | The content of that file, without the final newline, for [Docker secrets](https://docs.docker.com/compose/how-tos/use-secrets/). |

```yaml
environment:
  KAKUREMINO_ENGINES__BROWSER__TYPE: curl_cffi
  KAKUREMINO_ENGINES__BROWSER__PROXY: file:///run/secrets/browser_proxy
```

A reference to an unset variable or an unreadable file stops Kakuremino with an error naming it.

Inside a config file, `${NAME}` anywhere in a value is also replaced by the environment variable `NAME`, such
as `socks5h://${VPN_USER}:${VPN_PASS}@vpn.example:1080`. An unset variable is an error, so a typo can't turn
into an empty password; write `$${` for a literal `${`.

## Examples

### Recipe managers (Mealie, Tandoor)

A setup for recipe managers, based on the [benchmark](benchmark.md):

=== "`kakuremino.toml`"

    ```toml
    [engines]
    firefox = { type = "curl_cffi", impersonate = "firefox" }
    chrome = { type = "curl_cffi", impersonate = "chrome" }
    solver = { type = "flaresolverr", url = "http://flaresolverr:8191" }

    [[routes]]
    hosts = ["*"]
    chain = ["firefox", "chrome", "solver"]
    ```

=== "`kakuremino.yaml`"

    ```yaml
    engines:
      firefox: { type: curl_cffi, impersonate: firefox }
      chrome: { type: curl_cffi, impersonate: chrome }
      solver: { type: flaresolverr, url: "http://flaresolverr:8191" }

    routes:
      - hosts: ["*"]
        chain: [firefox, chrome, solver]
    ```

- **Firefox first:** in the benchmark, Firefox impersonation did at least as well as Chrome on all pages but
  one. Chrome is the fallback.
- **`solver` last:** FlareSolverr runs a real browser, so it's slow; it's only needed for challenge pages.
  Leave it out (and the FlareSolverr container) if you don't need those sites. In the benchmark,
  [Byparr](https://github.com/ThePhaseless/Byparr) got through on more of them; it works the same way
  (`url: "http://byparr:8191"`).
- **Special fingerprints only in their own routes:** a fingerprint that one site needs can be blocked
  elsewhere, so it isn't part of the general chain (see the next section).

#### Recipe sites that send an empty page

Some sites send a page whose content only a browser builds with JavaScript. Nothing blocks the request, so
Kakuremino keeps the curl_cffi answer, but it holds no recipe: the recipe manager reports that it found none,
and the page's title is generic instead of the recipe's name. In a test in December 2026, gousto.co.uk sent
curl_cffi a 1.5 KB page without the recipe, and FlareSolverr a 67 KB page with it. Send such sites straight to
the solver with a route of their own, before the `*` route:

=== "`kakuremino.toml`"

    ```toml
    [[routes]]
    hosts = ["www.gousto.co.uk"]
    chain = ["solver"]

    [[routes]]
    hosts = ["*"]
    chain = ["firefox", "chrome", "solver"]
    ```

=== "`kakuremino.yaml`"

    ```yaml
    routes:
      - hosts: ["www.gousto.co.uk"]
        chain: [solver]
      - hosts: ["*"]
        chain: [firefox, chrome, solver]
    ```

### Sites that need a particular fingerprint

Some sites, often behind Akamai or DataDome, let only one kind of client through, and which one differs per
site. Give such a site its own route, in front of the general one. These routes are the sites from the
[benchmark](benchmark.md#sites-that-need-a-particular-fingerprint), and worked as shown in December 2026:

=== "`kakuremino.toml`"

    ```toml
    [engines.firefox]
    type = "curl_cffi"
    impersonate = "firefox"

    [engines.chrome]
    type = "curl_cffi"
    impersonate = "chrome"

    [engines.safari]
    type = "curl_cffi"
    impersonate = "safari"

    [engines.mobile]
    type = "curl_cffi"
    impersonate = "chrome_android"

    # Firefox with Go's TLS fingerprint
    [engines.firefox_go]
    type = "curl_cffi"
    impersonate = "firefox"
    ja3 = "771,49195-49199-49196-49200-52393-52392-49161-49171-49162-49172-4865-4866-4867,0-11-65281-23-18-5-10-13-16-43-51,4588-29-23-24-25,0"

    # Albert Heijn (Netherlands): only Firefox gets past Akamai; with Go's TLS fingerprint in every run.
    [[routes]]
    hosts = ["ah.nl", "*.ah.nl"]
    chain = ["firefox_go"]

    # Albert Heijn (Belgium): Go's TLS fingerprint in every run, a mobile browser in some.
    [[routes]]
    hosts = ["ah.be", "*.ah.be"]
    chain = ["firefox_go", "mobile"]

    # Tesco Real Food: Chrome in one run, only Go's TLS fingerprint in another.
    [[routes]]
    hosts = ["realfood.tesco.com"]
    chain = ["chrome", "firefox_go"]

    # Stop & Shop recipes: only Safari or a mobile browser get past DataDome.
    [[routes]]
    hosts = ["recipecenter.stopandshop.com"]
    chain = ["safari", "mobile"]

    # Yiche (car prices): Tencent WAF lets only a mobile browser through.
    [[routes]]
    hosts = ["car.yiche.com"]
    chain = ["mobile"]

    # Cookpad: Chrome gets a page without the recipe data, so never Chrome here.
    [[routes]]
    hosts = ["cookpad.com", "*.cookpad.com"]
    chain = ["firefox", "safari"]

    # Every other site; Firefox first, since ebay.com refused Chrome in a run.
    [[routes]]
    hosts = ["*"]
    chain = ["firefox", "chrome"]
    ```

=== "`kakuremino.yaml`"

    ```yaml
    engines:
      firefox: { type: curl_cffi, impersonate: firefox }
      chrome: { type: curl_cffi, impersonate: chrome }
      safari: { type: curl_cffi, impersonate: safari }
      mobile: { type: curl_cffi, impersonate: chrome_android }
      firefox_go:  # Firefox with Go's TLS fingerprint
        type: curl_cffi
        impersonate: firefox
        ja3: "771,49195-49199-49196-49200-52393-52392-49161-49171-49162-49172-4865-4866-4867,0-11-65281-23-18-5-10-13-16-43-51,4588-29-23-24-25,0"

    routes:
      # Albert Heijn (Netherlands): only Firefox gets past Akamai; with Go's TLS fingerprint in every run.
      - hosts: ["ah.nl", "*.ah.nl"]
        chain: [firefox_go]
      # Albert Heijn (Belgium): Go's TLS fingerprint in every run, a mobile browser in some.
      - hosts: ["ah.be", "*.ah.be"]
        chain: [firefox_go, mobile]
      # Tesco Real Food: Chrome in one run, only Go's TLS fingerprint in another.
      - hosts: ["realfood.tesco.com"]
        chain: [chrome, firefox_go]
      # Stop & Shop recipes: only Safari or a mobile browser get past DataDome.
      - hosts: ["recipecenter.stopandshop.com"]
        chain: [safari, mobile]
      # Yiche (car prices): Tencent WAF lets only a mobile browser through.
      - hosts: ["car.yiche.com"]
        chain: [mobile]
      # Cookpad: Chrome gets a page without the recipe data, so never Chrome here.
      - hosts: ["cookpad.com", "*.cookpad.com"]
        chain: [firefox, safari]
      # Every other site; Firefox first, since ebay.com refused Chrome in a run.
      - hosts: ["*"]
        chain: [firefox, chrome]
    ```

- **Routes are matched in order**, so the specific sites come before `"*"`. A host pattern like `*.ah.nl`
  doesn't match `ah.nl` itself; list both.
- **A chain can hold a fallback:** on realfood.tesco.com Chrome got through in the morning and only
  `firefox_go` in the afternoon, so its route tries both.
- **A special fingerprint stays in its own route:** what one site needs can be blocked elsewhere, so
  `firefox_go`, `safari` and `mobile` aren't in the general chain.

### Finding the engine for a site

Bot protection changes over time, and which client gets through differs per site. `kakuremino probe <url>`
(or [`POST /api/v1/probe`](getting-started.md#post-apiv1probe)) tries every configured engine on its own,
then the fingerprints from the example above that your config doesn't have (`safari`, `mobile` and
`firefox_go`, marked `*`), and browser engines only when nothing else got through. It prints the results,
and a route to put in front of the general one:

```shell
docker compose exec kakuremino kakuremino probe https://recipecenter.stopandshop.com/recipes/93823/baked-macaroni-chicken-and-spinach-casserole
```

```text
engine        status  result                time  page
firefox       403     DataDome captcha    289 ms
chrome        403     DataDome captcha    270 ms
safari *      200     through           1,402 ms  Baked Macaroni, Chicken, and Spinach Casserole | Stop and Shop, 92,852 bytes
mobile *      200     through             550 ms  Baked Macaroni, Chicken, and Spinach Casserole | Stop and Shop, 92,852 bytes
firefox_go *  403     DataDome captcha    143 ms
* not in your config

Suggested route:
[engines.mobile]
type = "curl_cffi"
impersonate = "chrome_android"

[engines.safari]
type = "curl_cffi"
impersonate = "safari"

# In front of the general route ("*"): routes are matched in order.
[[routes]]
hosts = ["recipecenter.stopandshop.com"]
chain = ["mobile", "safari"]
```

- **Check the titles:** a block page the detection doesn't know counts as through too; its title, or a much
  smaller size than the others, gives it away.
- **The chain** holds the two fastest engines that got through (the second as a fallback, since sites
  change), then a browser engine when one got through. When the route that matches the host already gets
  through with its first engine, the probe says so instead.
- **The extra fingerprints** are skipped when your config has an engine of that name or with the same
  fingerprint, and they go without a proxy, even when your engines use one: `--configured-only` leaves them
  out.
- **`--all`** tries the browser engines even when another engine got through.
- The suggestion is in the config file's format (`--format` to choose). The results depend on the day, and
  on the IP address Kakuremino's requests come from.
