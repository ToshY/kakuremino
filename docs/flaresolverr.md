# FlareSolverr-compatible API

Kakuremino answers [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr)'s API, so any app that
supports FlareSolverr (such as Mealie, Prowlarr or Jackett) can use it without changes. Requests go through the
same [routes and engines](configuration.md) as the rest of the API.

| Without API keys | With `KAKUREMINO_API_KEYS` |
|---|---|
| `http://kakuremino:8000/flaresolverr` | `http://kakuremino:8000/flaresolverr/<api-key>` |

Use that as the app's FlareSolverr URL: apps append `/v1` themselves. FlareSolverr clients can't send an
`Authorization` header, so with API keys configured the key goes in the path, and the address without a
key answers `401`.

## Supported commands

| Command | Behaviour |
|---|---|
| `request.get` | Fetches `url`; `maxTimeout` (milliseconds) becomes the per-attempt timeout (max 300 s). |
| `request.post` | Posts `postData` as `application/x-www-form-urlencoded` to `url`. |
| `sessions.create`, `sessions.list`, `sessions.destroy` | Accepted so clients carry on, but Kakuremino keeps no browser sessions. |

Other request fields, such as `session`, `cookies`, `proxy` and `returnOnlyCookies`, are ignored.

The response has FlareSolverr's shape:

```json
{
  "status": "ok",
  "message": "Challenge solved!",
  "solution": {
    "url": "https://www.example.com/recipe",
    "status": 200,
    "headers": {"content-type": "text/html; charset=utf-8"},
    "response": "<!DOCTYPE html>...",
    "cookies": [
      {"domain": "www.example.com", "expiry": 1828476800, "httpOnly": true, "name": "session", "path": "/", "sameSite": "Lax", "secure": true, "value": "..."}
    ],
    "userAgent": "",
    "turnstile_token": null
  },
  "startTimestamp": 1796940992070,
  "endTimestamp": 1796940992380,
  "version": "<VERSION>"
}
```

- `message` is `Challenge solved!` when a fallback engine was needed, otherwise `Challenge not detected!`.
- When the final response still looks blocked, the target isn't allowed, or the request itself is invalid
  (not JSON, a missing or wrong parameter), the answer is status `500` with `"status": "error"` and the
  reason in `message`, as FlareSolverr does.
- With API keys configured, a missing or wrong key is answered with `401` before the request is read.
- `cookies` lists the cookies the target set, in FlareSolverr's format (`domain`, `expiry` for persistent
  cookies, `httpOnly`, `name`, `path`, `sameSite`, `secure`, `value`). When a `flaresolverr` engine
  answered, they're the browser's cookies, including Cloudflare's `cf_clearance`.
- `userAgent` is the User-Agent the target saw, when Kakuremino knows it: the browser's for a `flaresolverr`
  engine, or one Kakuremino sent itself. It's empty when a `curl_cffi` engine's impersonation chose it.
  Clients that reuse cookies for later requests need the matching User-Agent, so for those clients a
  `flaresolverr` engine is the reliable choice.

## Mealie

Mealie (3.32 and later) falls back to FlareSolverr when a site blocks its own scraper. Point it at
Kakuremino:

```yaml title="compose.yaml"
services:
  mealie:
    image: ghcr.io/mealie-recipes/mealie:v3.33.0
    environment:
      SCRAPER_FLARESOLVERR_URL: http://kakuremino:8000/flaresolverr
      # SCRAPER_FLARESOLVERR_URL: http://kakuremino:8000/flaresolverr/<api-key>   (with API keys)

  kakuremino:
    image: ghcr.io/toshy/kakuremino:1
    environment:
      KAKUREMINO_CONFIG: /config/kakuremino.yaml
    volumes:
      - ./kakuremino.yaml:/config/kakuremino.yaml:ro
```

Don't publish Kakuremino's port: Mealie reaches it over the Compose network.

For the config, see [Recipe managers](configuration.md#recipe-managers-mealie-tandoor): browser
impersonation first, then a FlareSolverr container for challenge pages.

Mealie can also use Kakuremino as a [forward proxy](forward-proxy.md#mealie), which covers recipe images too.
