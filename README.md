<div align="center">

<img src="docs/assets/logo.svg" alt="" width="160" height="160">

<h1>Kakuremino</h1>

An invisibility cloak for your HTTP requests.

[![Release](https://img.shields.io/github/v/release/toshy/kakuremino?label=Release&sort=semver&style=flat-square)](https://github.com/ToshY/kakuremino/releases)
[![Stars](https://img.shields.io/github/stars/toshy/kakuremino?label=Stars&style=flat-square&color=D9A441)](https://github.com/ToshY/kakuremino/stargazers)
[![Docs](https://img.shields.io/badge/Docs-toshy.github.io%2Fkakuremino-1F2A44?style=flat-square&logo=readthedocs&logoColor=white)](https://toshy.github.io/kakuremino)
[![License](https://img.shields.io/badge/License-BSD--3--Clause-blue?style=flat-square)](LICENSE)

[![Black](https://img.shields.io/github/actions/workflow/status/toshy/kakuremino/codestyle.yml?branch=main&label=Black&style=flat-square)](https://github.com/ToshY/kakuremino/actions/workflows/codestyle.yml)
[![Ruff](https://img.shields.io/github/actions/workflow/status/toshy/kakuremino/codequality.yml?branch=main&label=Ruff&style=flat-square)](https://github.com/ToshY/kakuremino/actions/workflows/codequality.yml)
[![Mypy](https://img.shields.io/github/actions/workflow/status/toshy/kakuremino/statictyping.yml?branch=main&label=Mypy&style=flat-square)](https://github.com/ToshY/kakuremino/actions/workflows/statictyping.yml)
[![Pytest](https://img.shields.io/github/actions/workflow/status/toshy/kakuremino/tests.yml?branch=main&label=Pytest&style=flat-square)](https://github.com/ToshY/kakuremino/actions/workflows/tests.yml)
[![Security check](https://img.shields.io/github/actions/workflow/status/toshy/kakuremino/security.yml?branch=main&label=Security%20check&style=flat-square)](https://github.com/ToshY/kakuremino/actions/workflows/security.yml)
![Coverage](https://img.shields.io/badge/Coverage-%E2%89%A596%25-brightgreen?style=flat-square)
![Python](https://img.shields.io/badge/Python-3.13-3776AB?style=flat-square&logo=python&logoColor=white)

<p>
  <a href="#why">Why</a> &bull;
  <a href="#features">Features</a> &bull;
  <a href="#how-it-works">How it works</a> &bull;
  <a href="#quick-start">Quick start</a> &bull;
  <a href="#documentation">Docs</a> &bull;
  <a href="#use-responsibly">Use responsibly</a> &bull;
  <a href="#development">Development</a>
</p>

</div>

---

<a id="why"></a>

## 💭 Why

You paste a recipe URL into your recipe manager and get `403 Forbidden`, a Cloudflare "Just a moment..." page,
or an Akamai challenge. The site isn't down; it just doesn't like how your app's HTTP client looks.

A *kakuremino* (隠れ蓑) is the straw cloak from Japanese folklore that makes its wearer invisible.
Kakuremino, a self-hosted proxy, sits between your app and the site, fetches the page the way a browser would,
and hands it back.

> [!NOTE]
> Of 110 pages that users of Mealie, Tandoor and other scrapers reported blocked, Kakuremino got through on 102.
> In a comparison on the same pages, it got through on 106 with [TRAWL](https://github.com/germondai/trawl) as
> its browser engine (TRAWL alone: 104; [Scrapling](https://github.com/D4Vinci/Scrapling): 97).
> See the [benchmark](https://toshy.github.io/kakuremino/benchmark/).

<a id="features"></a>

## ✨ Features

- **Browser impersonation:** Chrome, Firefox, Safari, Edge and mobile TLS and HTTP/2 fingerprints with
  [curl_cffi](https://github.com/lexiforest/curl_cffi), or your own JA3.
- **Routes per site:** each with a chain of engines; when a response looks blocked, the next engine tries.
  Optionally a route remembers which engine works per site, and tries that one first. `kakuremino probe <url>`
  finds which engine gets through to a site, and suggests its route.
- **Block detection:** Cloudflare, Akamai, PerimeterX, DataDome, AWS WAF, Imperva Incapsula, SafeLine and
  Tencent WAF pages, including challenges served with status 200 or 202.
- **A real browser as last resort:** any FlareSolverr-compatible solver, such as
  [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr), [Byparr](https://github.com/ThePhaseless/Byparr)
  or [TRAWL](https://github.com/germondai/trawl), and optionally reusing what it solved for later requests.
- **Another Kakuremino as engine:** send the sites that block your server's address to a second Kakuremino in
  another network.
- **Three ways in:** a REST API, a FlareSolverr-compatible API (a drop-in for Mealie, Prowlarr and others),
  and an HTTP(S) forward proxy.
- **Proxy pools:** rotation, retries and cooldowns; proxy lists, DNS-based sources (one hostname, many
  servers) and a VPN provider's server list built in, any VPN through Gluetun.
- **Safe by default:** no requests to private networks (checked on every redirect), optional API keys,
  secrets kept out of logs and answers, size and connection limits.
- **A small image:** distroless, non-root, every dependency locked; amd64 and arm64.

<a id="how-it-works"></a>

## ⚙️ How it works

```mermaid
flowchart LR
    app["Your app or script"] -->|URL| k["Kakuremino"]
    k --> route{"Route for<br/>the host"}
    route --> e1["curl_cffi<br/>Firefox fingerprint"]
    e1 -->|blocked| e2["curl_cffi<br/>Chrome fingerprint"]
    e2 -->|blocked| e3["FlareSolverr<br/>real browser"]
    e1 & e2 & e3 -->|real page| app
```

An example chain: two [curl_cffi](https://github.com/lexiforest/curl_cffi) engines with different browser
fingerprints, then a real browser for challenge pages (the setup the benchmark above supports). Out of the box,
Kakuremino uses the first two (curl_cffi with Firefox's fingerprint, then Chrome's) for every host; engines,
chains and routes are yours to configure, in TOML, YAML or environment variables.

<a id="quick-start"></a>

## 🐳 Quick start

### Docker

```shell
docker run --rm -p 8000:8000 ghcr.io/toshy/kakuremino:1
```

### Docker Compose

```yaml
services:
  kakuremino:
    image: ghcr.io/toshy/kakuremino:1
    restart: unless-stopped
    ports:
      - "8000:8000"
    # Optional: your own engines and routes (see the Configuration docs).
    # environment:
    #   KAKUREMINO_CONFIG: /config/kakuremino.yaml
    # volumes:
    #   - ./kakuremino.yaml:/config/kakuremino.yaml:ro
```

```shell
docker compose up -d
```

### Try it

```shell
curl --get --data-urlencode 'url=https://www.allrecipes.com/' http://localhost:8000/api/v1/fetch
```

> [!IMPORTANT]
> Percent-encode the target URL: it travels in the `url` query parameter, so its own `?`, `&`, `#` or `+`
> would otherwise break it (`&page=2` would get lost, `+` would turn into a space). `--data-urlencode` does
> this for you; when you put the URL in a link or an address bar yourself, encode it first.

<a id="documentation"></a>

## 📖 Documentation

The documentation is available at **[toshy.github.io/kakuremino](https://toshy.github.io/kakuremino)**.

<a id="use-responsibly"></a>

## ⚠️ Use responsibly

Kakuremino gets past bot protection that websites put up on purpose. Doing so can break a site's terms
of use, and in some places the law. It is meant for personal, self-hosted use, such as letting your own
recipe manager import a page you could open in your browser. Keep the request rate low, respect what a
site asks of automated clients where you can, and don't use it to collect personal data, overload sites or
get around logins and paywalls. You are responsible for how you use it; the software comes without any
warranty (see [`LICENSE`](LICENSE)).

<a id="development"></a>

## 🛠️ Development

Everything runs in Docker through [Task](https://taskfile.dev), with no local Python environment needed: see
[Development](https://toshy.github.io/kakuremino/development/) in the docs for the setup, the checks and the dev
container.

<a id="contributing"></a>

## 🤝 Contributing

Reports of pages Kakuremino misjudges, fixes and new engines are welcome: see [`CONTRIBUTING.md`](CONTRIBUTING.md), and the
[AI usage policy](AI_POLICY.md) if you use AI tools. Report security issues privately, as described in the
[security policy](.github/SECURITY.md).

<a id="license"></a>

## ⚖️ License

BSD 3-Clause; see [`LICENSE`](LICENSE).
