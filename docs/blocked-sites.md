# When a site stays blocked

Kakuremino has no way past bot protection of its own: it chooses an engine per site, runs it, and recognises
block pages so the next engine gets a turn. Whether a page gets through depends on the engines (curl_cffi's
browser fingerprints, a browser solver), on the IP address they connect from, and on the site.

## Find out what gets through

Run [`kakuremino probe <url>`](configuration.md#finding-the-engine-for-a-site) where Kakuremino runs. It tries
each engine on its own, plus a few fingerprints your config doesn't have, and suggests a route.

- **An engine gets through:** put the suggested route in your config, in front of the general one. Nothing
  else is needed.
- **Nothing gets through:** the engines can't get past this site from this connection. Try:
    1. **Another IP address:** a [proxy pool](proxy-pools.md), with residential or mobile proxies, or a
       [VPN provider's proxies](providers.md). Many blocks are about the address, not the client.
    2. **Another browser solver:** in the [benchmark](benchmark.md#byparr-or-flaresolverr), Byparr got
       through on more pages than FlareSolverr, which never got past AWS WAF or Akamai there; and
       [TRAWL as the last engine](configuration.md#example-trawl-as-the-last-engine) on more still. Once a
       solver gets through, [`reuse_minutes`](configuration.md#reusing-a-solved-challenge) saves most of its
       solves.
    3. **Another Kakuremino elsewhere:** when the site blocks this connection for every engine, a second
       Kakuremino in another network may get through: check with its own `probe`, then send only that site to
       it with a [`kakuremino` engine](configuration.md#kakuremino).

When an engine fails on its own, the place to report it is that engine's project, not Kakuremino:
[curl_cffi](https://github.com/lexiforest/curl_cffi), [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr),
[Byparr](https://github.com/ThePhaseless/Byparr) or [TRAWL](https://github.com/germondai/trawl). Pages behind a
login, a paywall or a CAPTCHA a person has to solve are out of scope.

## When to open an issue here

Open a "Wrong result on a site" issue only when Kakuremino itself gets it wrong:

| Case | What you see |
|---|---|
| **A block page counted as a success** | The answer is a challenge or "access denied" page, but the attempts show no block, so the chain stopped there. |
| **A real page counted as blocked** | The attempts say blocked, but the body is the page you wanted. |
| **An engine gets through on its own, but not through Kakuremino** | Calling FlareSolverr or curl_cffi directly gets the page; through Kakuremino, with the same engine and connection, it doesn't. |

The issue form asks for the output of `kakuremino probe` and `kakuremino fetch`, and for the third case the
direct call and its result.
