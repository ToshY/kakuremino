---
title: Kakuremino
---

<style>
  .md-typeset h1 { display: none; }
</style>

<div align="center" markdown>
![Kakuremino](assets/logo.svg){ width="160" height="160" }
</div>

<h2 align="center"><i>An invisibility cloak for your HTTP requests</i></h2>

A *kakuremino* (隠れ蓑) is the straw cloak from Japanese folklore that makes its wearer invisible. Kakuremino is a
self-hosted proxy that fetches pages behind bot protection for your apps and scripts: it dresses each request
up as a real browser, and only starts an actual browser when that isn't enough.

## What you can do

<div class="grid cards" markdown>

-   :material-api: **[Fetch through an API](getting-started.md#endpoints)**

    ---

    `POST /api/v1/fetch` returns the page and every engine that was tried; `GET /api/v1/fetch?url=` returns
    the target's response as-is.

-   :material-swap-horizontal: **[Replace FlareSolverr](flaresolverr.md)**

    ---

    A FlareSolverr-compatible API, so Mealie, Prowlarr, Jackett and others use Kakuremino without changes.

-   :material-shield-lock-outline: **[Proxy any client](forward-proxy.md)**

    ---

    An HTTP(S) forward proxy: point a client at it and its requests, images included, go through the engines.

-   :material-earth: **[Rotate VPN and proxy exits](proxy-pools.md)**

    ---

    Proxy pools with rotation, retries and cooldowns: proxy lists, DNS names, a VPN provider's server list,
    or any VPN through Gluetun.

-   :material-console: **[Use it from the terminal](getting-started.md#cli)**

    ---

    `kakuremino fetch <url>` takes and prints the same shapes as the API.

-   :material-chart-bar: **[See how it does](benchmark.md)**

    ---

    On 110 pages that scrapers reported blocked, Kakuremino got through on 102; in a comparison, on 106 with
    TRAWL as its browser engine.

</div>

## Quick start

```shell
docker run --rm -p 8000:8000 ghcr.io/toshy/kakuremino:1

curl --get --data-urlencode "url=https://www.allrecipes.com/" \
  http://localhost:8000/api/v1/fetch
```

Without a config file, every host is tried with Firefox's fingerprint, then Chrome's. See
[Getting Started](getting-started.md) for the API, the CLI and API keys, and [Configuration](configuration.md)
for routes, engines and a browser for challenge pages.

!!! warning "Use responsibly"

    Kakuremino gets past bot protection that websites put up on purpose. Doing so can break a site's terms
    of use, and in some places the law. It is meant for personal, self-hosted use, such as letting your own
    recipe manager import a page you could open in your browser. Keep the request rate low, respect what a
    site asks of automated clients where you can, and don't use it to collect personal data, overload sites or
    get around logins and paywalls. You are responsible for how you use it; the software comes without any
    warranty (see the license).

## How it works

Kakuremino fetches a URL through a chain of *engines*. When a response looks like a bot-protection block
(for example a challenge page, or a `403` with Cloudflare's `cf-mitigated` header), the next engine in the
chain is tried. Which chain is used depends on the target host.

### Fingerprints first

- :material-fingerprint: **Browser impersonation:** Chrome, Firefox, Safari, Edge and mobile TLS and HTTP/2
  fingerprints with [curl_cffi](https://github.com/lexiforest/curl_cffi), or your own JA3. Most protected
  pages need nothing more, in about a second.
- :material-routes: **Routes per site:** a site that only lets one kind of client through gets its own chain,
  or a route [remembers](configuration.md#remembering-what-works) which engine works per site.
- :material-magnify-scan: **Block detection:** Cloudflare, Akamai, PerimeterX, DataDome, AWS WAF, Imperva
  Incapsula, SafeLine and Tencent WAF pages, including challenges served with status 200 or 202.

### A browser as a last resort

- :material-web: **Any FlareSolverr-compatible solver:** [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr),
  [Byparr](https://github.com/ThePhaseless/Byparr) or [TRAWL](https://github.com/germondai/trawl), in their
  own containers, only for the pages the fingerprints can't get.

### Safe and small

- :material-shield-check-outline: **Safe by default:** no requests to private networks (checked on every
  redirect), optional API keys, secrets kept out of logs and answers, size and connection limits.
- :material-package-variant-closed: **A small image:** distroless, non-root, every dependency locked; amd64 and
  arm64, 139 MB.
- :material-puzzle-outline: **Extensible:** engine types from [plugins](plugins.md).

## Source

The source code is [on GitHub](https://github.com/ToshY/kakuremino), under the BSD 3-Clause license.

!!! info

    The documentation website is based on the `main` branch.
