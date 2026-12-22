# Benchmark

How Kakuremino does on pages that scrapers' users reported blocked, and how it compares with
[Scrapling](https://github.com/D4Vinci/Scrapling) and [TRAWL](https://github.com/germondai/trawl) on the same
pages.

!!! abstract "At a glance"

    - **110 pages**, run on 22 December 2026 from a residential IP address.
    - **Kakuremino got through on 102**: 94 with browser fingerprints alone, 8 more with a real browser.
    - **In a comparison on 13 December, with TRAWL as its browser engine, 106**: more than TRAWL on its own
      (104) or Scrapling (97).
    - Kakuremino needed a real browser on 8 pages; TRAWL used its browser on 29.

## How it's run

### The pages

Pages that users of Mealie, Tandoor, recipe-scrapers, curl_cffi, curl-impersonate, FlareSolverr, Byparr and
Scrapling reported blocked, in `scripts/sites.txt`. Pages behind logins or paywalls, CAPTCHA demos and search
engines are left out.

### The engines

Every page is fetched with each curl_cffi engine on its own: `plain` (no impersonation), `chrome`,
`firefox`, `safari`, `firefox_go` (Firefox with Go's TLS fingerprint) and `chrome_android`. When all of them
are blocked, two FlareSolverr-compatible solvers try too, each with a real browser:
[FlareSolverr](https://github.com/FlareSolverr/FlareSolverr) and [Byparr](https://github.com/ThePhaseless/Byparr).
The benchmark is in the repository: `task benchmark` (see [Development](development.md)).

### Judging

Responses are judged by Kakuremino's block detection. A solver sometimes answers `200` with a challenge or
block page the detection doesn't know, so the pages only a browser got were also checked by hand; the
benchmark lists them with their title and size for that.

## Results

### By outcome

| Result | Pages |
|---|---|
| Not blocked, even for a plain client | 45 |
| Blocked for a plain client, fine with Firefox and Chrome impersonation (Cloudflare, PerimeterX, Akamai, and the `402` answers of allrecipes, seriouseats and eatingwell) | 42 |
| Only with a particular fingerprint ([below](#sites-that-need-a-particular-fingerprint)) | 7 |
| Only with a real browser (Cloudflare challenge pages, AWS WAF on imdb.com, Akamai on hilton.com) | 8 |
| Not with any engine: CAPTCHAs (DataDome on allegro.pl and ha.com), block pages (Akamai on magazineluiza.com.br, Imperva Incapsula on abc.austintexas.gov), challenge pages (ozon.ru, SafeLine on tvri.go.id, AWS WAF on vectorstock.com, bayut.com) | 8 |

Kakuremino got through on **102 of the 110 pages**: 94 with curl_cffi alone, and 8 more with a real browser.

### Byparr or FlareSolverr

Byparr got through on all 8 browser pages. FlareSolverr got through on 4 to 6 of them (runs differ), and
never on imdb.com (AWS WAF) or hilton.com (Akamai: an error page with a reference number). Use Byparr, or put both in the chain; or TRAWL, which got
through on even more (see [below](#compared-with-scrapling-and-trawl)).

### Observations

- **Firefox or Chrome:** both got through on the same pages, except the ones in the table below: ah.nl,
  ah.be and ebay.com only with Firefox, realfood.tesco.com only with Chrome (among the two). On cookpad.com
  Chrome got a page without the recipe data.
- **Results change, even within a day:** in a morning run Chrome got through on realfood.tesco.com, in the
  afternoon only Firefox with Go's TLS fingerprint did. A VPN or data-centre IP address is blocked more often
  (see [IP reputation](providers.md#ip-reputation-vpn-addresses-can-do-worse)).

### Sites that need a particular fingerprint

| Site | What got through |
|---|---|
| cookpad.com | Firefox or Safari impersonation (Chrome got a page without the recipe data) |
| realfood.tesco.com | Chrome, or Firefox with Go's TLS fingerprint; in an earlier run only the latter |
| fanfiction.net | Chrome, Firefox, Safari or mobile Chrome; not Firefox with Go's TLS fingerprint (earlier runs: not mobile Chrome) |
| recipecenter.stopandshop.com | only Safari or mobile Chrome impersonation; the others got a DataDome CAPTCHA |
| ah.nl (Albert Heijn) | Firefox impersonation, with or without Go's TLS fingerprint (earlier runs: only with it) |
| ah.be (Albert Heijn) | Firefox (also with Go's TLS fingerprint) or Safari impersonation |
| ebay.com | Firefox impersonation, with or without Go's TLS fingerprint |
| car.yiche.com | only mobile impersonation (`chrome_android`); the others got Tencent WAF's captcha page |

How to give such a site its own engine and route: [Sites that need a particular
fingerprint](configuration.md#sites-that-need-a-particular-fingerprint).

### Checked by hand

The block pages of Imperva Incapsula, SafeLine, Tencent WAF and ozon.ru (served with status `200`, or
SafeLine's `468`) are judged as blocks by the detection, so the chain moves on to the next engine. These still
need a look by hand, since none of them names its vendor and so they aren't rules: Akamai's custom block pages
(magazineluiza.com.br, hilton.com), bayut.com's challenge script, a plain client's 7-byte `Success` on
hilton.com, and an error page FlareSolverr sometimes returns ("Looks like there is no connection").

## Compared with Scrapling and TRAWL

Two other tools ran on the same 110 pages on 13 December, on the same day as a Kakuremino run and from the
same IP address, judged the same way. The figures in this section are from that day.

### The tools

- [Scrapling](https://github.com/D4Vinci/Scrapling) 0.5.3, a popular Python scraping framework, with its two
  fetchers for blocked pages: `Fetcher` (curl_cffi with Chrome's fingerprint) and `StealthyFetcher` (a stealth
  Chromium that also handles Cloudflare's challenges, `solve_cloudflare=True`).
- [TRAWL](https://github.com/germondai/trawl) 2.0.0, a self-hosted scraping service that tries plain HTTP first
  and then a stealth Firefox (Camoufox), with its defaults plus the virtual display its docs ask for on
  DataDome sites (`BROWSER_VIRTUAL_DISPLAY=true`). TRAWL also offers a FlareSolverr-compatible API, so
  Kakuremino can use it as its [solver engine](configuration.md#flaresolverr).

| | Kakuremino | TRAWL | Scrapling |
|---|---|---|---|
| What it is | A self-hosted proxy | A self-hosted scraping service | A Python scraping framework |
| HTTP API | ✅ | ✅ | ❌ (library, CLI, MCP server) |
| FlareSolverr-compatible API | ✅ | ✅ | ❌ |
| Forward proxy | ✅ | ✅ | ❌ |
| Browser fingerprints without a browser | ✅ curl_cffi, several per site | Firefox's, opt-in | ✅ curl_cffi |
| Its own browser | ❌ uses FlareSolverr, Byparr or TRAWL | ✅ Camoufox (Firefox) | ✅ Patchright (Chromium) |
| Solves CAPTCHAs | ❌ by design | ✅ | ✅ Cloudflare Turnstile |
| Proxy rotation | ✅ pools, VPN sources | ✅ a residential proxy tier | ✅ |
| License | BSD-3-Clause | AGPL-3.0 | BSD-3-Clause |
| Docker image (unpacked) | 139 MB | 2.47 GB | 1.7 GB |

### Pages through

| | Pages through (of 110) |
|---|---|
| Kakuremino: curl_cffi engines (six fingerprints) | 93 |
| Kakuremino: plus FlareSolverr and Byparr | 101 |
| **Kakuremino: plus TRAWL as its solver engine** | **106** |
| TRAWL on its own | 104 |
| Scrapling `Fetcher` | 87 |
| Scrapling `StealthyFetcher` | 94 |
| Scrapling, either fetcher | 97 |

### Findings

- **Kakuremino with TRAWL as its last engine did best.** TRAWL's browser got through on the DataDome and Akamai
  pages that FlareSolverr and Byparr can't (allegro.pl, ha.com, magazineluiza.com.br, ozon.ru, and
  vectorstock.com's AWS WAF); Kakuremino's fingerprints got ebay.com, where TRAWL's browser got a `403`.
- **A browser only where it's needed:** Kakuremino needed a real browser on 8 pages, TRAWL used its browser on
  29. Kakuremino's curl_cffi engines take about a second per page; Scrapling's `StealthyFetcher` took 9 seconds
  per page (median), and up to 317 seconds on challenge pages.
- **Sites that want one particular client:** on ah.nl (twice), ah.be and recipecenter.stopandshop.com,
  Kakuremino got through with the one fingerprint they accept; neither Scrapling fetcher did.
- **CAPTCHAs:** TRAWL solves them by default, and did on 3 pages (reCAPTCHA on archive.ph, Turnstile on
  careerjet.cz and linux.do) that Kakuremino got without one. Kakuremino doesn't solve CAPTCHAs.
- **Nobody got through** on car.yiche.com (Tencent; Kakuremino has since, with mobile Chrome), bayut.com and
  abc.austintexas.gov (Imperva Incapsula); only `StealthyFetcher` on tvri.go.id (SafeLine WAF).
- TRAWL and Scrapling ran after Kakuremino that day, from an IP address the sites had already seen several
  times. Scrapling and TRAWL also do more than fetching (parsing, crawling, MCP); this compares only getting
  blocked pages.
