# Proxy pools

A proxy pool is a named set of upstream proxies, for example the SOCKS5 servers of a VPN subscription or a
list of residential proxies. An engine that uses a pool sends each request through a proxy from it,
picked at random per request.

=== "`kakuremino.toml`"

    ```toml
    [[proxy_pools.vpn.sources]]
    urls = [
      "socks5h://${VPN_USER}:${VPN_PASS}@fr1.vpn.example:1080",
      "socks5h://${VPN_USER}:${VPN_PASS}@de1.vpn.example:1080",
    ]

    [engines.browser_vpn]
    type = "curl_cffi"
    impersonate = "chrome"
    proxy_pool = "vpn"

    [[routes]]
    hosts = ["*"]
    chain = ["browser_vpn"]
    ```

=== "`kakuremino.yaml`"

    ```yaml
    proxy_pools:
      vpn:
        sources:
          - urls:
              - socks5h://${VPN_USER}:${VPN_PASS}@fr1.vpn.example:1080
              - socks5h://${VPN_USER}:${VPN_PASS}@de1.vpn.example:1080

    engines:
      browser_vpn:
        type: curl_cffi
        impersonate: chrome
        proxy_pool: vpn

    routes:
      - hosts: ["*"]
        chain: [browser_vpn]
    ```

## Sources

A pool combines the proxies of its `sources` (which source fits which provider: see
[VPN and proxy providers](providers.md)):

| Source | Description |
|---|---|
| `urls` | A list of proxy URLs: `http://`, `https://`, `socks4://`, `socks5://` or `socks5h://`. With `socks5h://` the proxy resolves target hostnames; with `socks5://` Kakuremino does. |
| `dns` | A proxy URL, or a list of them, whose hostnames are resolved into one proxy per IP address, for providers that put many servers behind one name. Options: `refresh_minutes` (default 60) and `ipv6` (default `false`: IPv4 addresses only). |
| `list` | Proxies from a list, downloaded from an `http(s)://` URL or read from a file (an absolute path), one per line, read again every `refresh_minutes` (default 60). Option: `scheme` (default `http`) for lines without one. |
| `nordvpn` | NordVPN's SOCKS5 or HTTPS proxy servers, from NordVPN's server list. Options: `protocol` (default `socks5`), `countries`, `max_load` (default 50), `refresh_minutes` (default 60). Needs the pool's `username` and `password`. |

### The `dns` source

Some providers put all their proxy servers behind one hostname, often one per country (see
[VPN and proxy providers](providers.md) for which ones). Used as one proxy, the system would pick a single
address; the `dns` source turns every address behind the name into its own proxy, so rotation and
[cooldowns](#cooldowns) work per server:

=== "`kakuremino.toml`"

    ```toml
    [proxy_pools.vpn]
    username = "env://VPN_USER"
    password = "env://VPN_PASS"
    rotation = "round_robin"

    [[proxy_pools.vpn.sources]]
    dns = "socks5://proxy.vpn.example:1080"
    ```

=== "`kakuremino.yaml`"

    ```yaml
    proxy_pools:
      vpn:
        username: env://VPN_USER
        password: env://VPN_PASS
        sources:
          - dns: socks5://proxy.vpn.example:1080
        rotation: round_robin
    ```

- The name is resolved at startup and again every `refresh_minutes`, in the background. Each refresh
  does a few lookups, since round-robin DNS may answer with only some of the servers each time, and
  addresses from the previous refresh are kept one more round.
- If a refresh fails, the previous addresses stay. If the name can't be resolved at startup, the pool is
  empty until a refresh succeeds, and its engines fail with "no usable proxy".
- Proxies show as `socks5://proxy.vpn.example:1080 (203.0.113.10)`: the name and the address.
- Some providers' SOCKS5 servers can't resolve target hostnames themselves: use `socks5://` for those (then
  Kakuremino resolves them), not `socks5h://`.
- For a provider with one name per city or country, give the names as a list; each is resolved on its own:

    ```yaml
    sources:
      - dns:
          - socks5://city1.vpn.example:1080
          - socks5://city2.vpn.example:1080
    ```

### The `list` source

Proxy services often offer your proxies as a download link, and other tools write proxy lists to a file. A
`list` source reads such a list:

=== "`kakuremino.toml`"

    ```toml
    [[proxy_pools.shop.sources]]
    list = "env://PROXY_LIST_URL"      # e.g. a download link from the proxy service
    scheme = "http"
    refresh_minutes = 60
    ```

=== "`kakuremino.yaml`"

    ```yaml
    proxy_pools:
      shop:
        sources:
          - list: env://PROXY_LIST_URL      # e.g. a download link from the proxy service
            scheme: http
            refresh_minutes: 60
    ```

One proxy per line, in one of these forms:

| Line | Proxy |
|---|---|
| `socks5h://user:password@203.0.113.7:1080` | as written |
| `198.51.100.1:8080` | `http://198.51.100.1:8080` (with `scheme: http`), with the pool's credentials if set |
| `198.51.100.2:8080:user:password` | `http://user:password@198.51.100.2:8080` |

- Blank lines and lines starting with `#` are skipped, and so are lines that aren't proxies (counted in
  the log, never shown: they can hold credentials) and duplicates. Use the URL form for an IPv6 address or
  a password with `:` in it.
- A local list is an absolute path: `list: /config/proxies.txt`. Don't write it as a `file://` value:
  such values are replaced by the file's content when the config loads (see
  [Secret references](configuration.md#secret-references)), so the list wouldn't be read again.
- Proxies whose host resolves to a private, loopback or other non-public address are skipped, unless
  [`allow_private_targets`](configuration.md) is on: whoever can change the list mustn't open your
  internal network to API callers. Proxies you write in the config yourself (`urls`, `dns`, an engine's
  `proxy`) may be private, such as a [Gluetun](providers.md#vpns-without-a-proxy-gluetun) container.
- The list is read at startup and again every `refresh_minutes`. If it can't be read, is larger than 1 MB
  or has no proxies, the previous proxies stay. At most 10,000 proxies are used.
- A download link often contains a token, so keep it out of the config file (`env://`) and the logs: only
  its scheme and host are logged.
- The pool's `username` and `password` go only to `host:port` lines. A line written as a URL keeps its own
  credentials, or none: whoever can change the list then can't send the pool's login to a host of their
  choosing. For the same reason, a pool with a `username` and `password` only accepts a list from an
  `https://` URL or a file, not over plain `http://`.
- A [FlareSolverr engine](configuration.md#flaresolverr) can't use a pool with a `list` source: its proxies
  are only known at runtime, and FlareSolverr can't use `https` proxies or credentials per request.

### The `nordvpn` source

The `nordvpn` source gets NordVPN's current proxy servers from its server list and uses the online ones:

=== "`kakuremino.toml`"

    ```toml
    [proxy_pools.nord]
    username = "env://NORDVPN_USER"
    password = "env://NORDVPN_PASS"
    refusal_scope = "pool"

    [[proxy_pools.nord.sources]]
    [proxy_pools.nord.sources.nordvpn]
    protocol = "https"         # optional: socks5 (default) or https
    countries = ["SE", "CH"]   # optional, two-letter country codes; empty: every country
    max_load = 50              # optional, in percent
    ```

=== "`kakuremino.yaml`"

    ```yaml
    proxy_pools:
      nord:
        username: env://NORDVPN_USER
        password: env://NORDVPN_PASS
        sources:
          - nordvpn:
              protocol: https       # optional: socks5 (default) or https
              countries: [SE, CH]   # optional, two-letter country codes; empty: every country
              max_load: 50          # optional, in percent
        refusal_scope: pool
    ```

- **Protocol:** NordVPN has two kinds of proxy servers, and the same credentials work on both:

    | `protocol` | Servers | Used as |
    |---|---|---|
    | `socks5` (default) | SOCKS5 servers, only in a few countries (in December 2026: 57 servers in the Netherlands, Sweden and the United States) | `socks5h://socks-se8.nordvpn.com:1080` |
    | `https` | HTTPS proxy servers, about 6,700 in 150 countries | `https://de1545.proxy.nordvpn.com:89` |

    An HTTPS proxy server's certificate is for `*.proxy.nordvpn.com`, so Kakuremino uses server
    `de1545.nordvpn.com` under that name. The connection to the proxy is encrypted too.
- **Credentials:** NordVPN's *service credentials*, found in your NordVPN account's manual setup section,
  not your account e-mail and password. They're required, set on the pool.
- **Load:** servers are ordered from least to most loaded, and only those at or below `max_load` are used.
  If none is, all of them are.
- **`refusal_scope: pool`** is recommended: NordVPN refuses logins for the whole account for a while (for
  example after too many attempts), so trying the other servers wouldn't help. Kakuremino then benches the
  whole pool for 15 minutes instead of sending more failing logins.
- The list is fetched at startup and every `refresh_minutes`. If fetching fails, or the answer has no usable
  servers (none online, or none in the chosen countries), the previous proxies stay, as with a `list` source.
- A [FlareSolverr engine](configuration.md#flaresolverr) can't use a `nordvpn` pool: FlareSolverr ignores
  proxy credentials per request, and can't use `https` proxies.
- The server list is public but not officially documented by NordVPN, so it may change without notice.
  Kakuremino skips entries it can't read rather than failing (and servers whose hostname isn't a
  `<name>.nordvpn.com` name, since the credentials go there), and logs how many servers it loaded.

## Credentials

Most VPN providers use one login for all their proxies. Set it on the pool with `username` and `password`:
it's added to every proxy of the pool that has no credentials in its own URL (from a `list`, only to its
`host:port` lines), and characters such as `@`,
`:` or `/` in a password need no escaping.

Keep the values out of the config file, using any of these:

- **Environment variables per pool:** like every [setting](configuration.md#environment-variables), a
  pool's credentials can be set as `KAKUREMINO_PROXY_POOLS__<NAME>__USERNAME` and
  `KAKUREMINO_PROXY_POOLS__<NAME>__PASSWORD`, where
  `<NAME>` is the pool's name (lowercase in the config):

    ```shell
    KAKUREMINO_PROXY_POOLS__VPN__USERNAME=<username>
    KAKUREMINO_PROXY_POOLS__VPN__PASSWORD=<password>
    ```

- **References:** `env://NAME` reads another variable, `file:///run/secrets/name` a secret file, and
  `${NAME}` inside the config file is replaced by a variable; see
  [Secret references](configuration.md#secret-references).

## Behaviour

- Each request gets the pool's proxies in the order of its [rotation](#rotation). The first try uses the
  first proxy; each [retry](configuration.md#retries-every-engine) uses the next one (starting over after
  the last). When the retries are used up, the route's chain moves on to the next engine. Set `retries`
  on pool engines, and add `blocked` to `retry_on` to try another IP when a site blocks one.
- Kakuremino never falls back to a direct connection for a pool engine: your own IP isn't exposed.
- Proxies are part of your configuration, so they aren't subject to the
  [safety check](getting-started.md#safety); they may live on your own network.
- The proxy an attempt used shows up, without credentials, in the API's `attempts`, the logs and the
  `kakuremino fetch` output; `GET /api/v1/engines` lists every pool's proxies, also without credentials.

## Rotation

=== "`kakuremino.toml`"

    ```toml
    [proxy_pools.vpn]
    rotation = "sticky"      # random (default), round_robin or sticky
    sticky_minutes = 30      # sticky only

    [[proxy_pools.vpn.sources]]
    dns = "socks5://proxy.vpn.example:1080"
    ```

=== "`kakuremino.yaml`"

    ```yaml
    proxy_pools:
      vpn:
        sources:
          - dns: socks5://proxy.vpn.example:1080
        rotation: sticky      # random (default), round_robin or sticky
        sticky_minutes: 30    # sticky only
    ```

| Rotation | Order per request |
|---|---|
| `random` | Shuffled. |
| `round_robin` | Each request starts at the next proxy, so the load spreads evenly. |
| `sticky` | A target host keeps the proxy it last succeeded with, for `sticky_minutes` (default 30) after its last use; a new host gets a random one. If that proxy fails or is benched, the host moves to the next one that works and sticks to that. |

Use `sticky` for sites that tie a session to the IP address, such as Cloudflare's `cf_clearance` cookie or
a login: switching IP on every request would throw those away. The host is the exact hostname, so
`www.example.com` and `static.example.com` can get different proxies.

## Cooldowns

When a proxy itself fails, it's **benched**: left out of the rotation for a while.

- **Down:** the proxy can't be resolved or connected to. Benched for 5 minutes, doubling each time it
  happens again (10, 20, 40 minutes and so on), up to 6 hours. A success resets that.
- **Login refused:** a SOCKS5 server rejects the credentials, or an HTTP proxy answers `407`. With
  `refusal_scope: proxy` (default) that proxy is benched like a down one. With `refusal_scope: pool`, the
  whole pool is benched for 15 minutes, for providers that refuse logins account-wide for a while.
- **Not benched:** blocked responses, errors from the target site, and timeouts (a slow proxy and a slow
  site look the same). A block is about the site, not the proxy.
- If every proxy is benched, the one whose bench ends soonest is still tried, rather than failing without
  trying.
- Benching is remembered in memory only, and starts fresh when Kakuremino restarts. It's driven by real
  requests; idle proxies aren't checked in the background.

A warning is logged when a proxy or pool is benched, and an info line when a benched proxy works again.

### `GET /api/v1/proxies`

Every pool's state: per proxy (without credentials) whether it's `ok` or `benched`, the seconds left on its
bench, its consecutive failures and its last error. Requires an API key when keys are configured.

```json
{
  "pools": {
    "vpn": {
      "rotation": "round_robin",
      "refusal_scope": "proxy",
      "pool_benched_seconds": 0,
      "sticky_hosts": 0,
      "proxies": [
        {"proxy": "socks5h://fr1.vpn.example:1080", "state": "benched", "benched_seconds": 298, "failures": 1, "last_error": "Failed to perform, curl: (97) User was rejected by the SOCKS5 server (1 1)."},
        {"proxy": "socks5h://de1.vpn.example:1080", "state": "ok", "benched_seconds": 0, "failures": 0, "last_error": null}
      ]
    }
  }
}
```

## Which engines can use a pool

| Engine | Pools |
|---|---|
| `curl_cffi` | `proxy_pool` instead of `proxy` (not both). |
| `flaresolverr` | `proxy_pool` instead of `proxy`, with only `http://`, `socks4://` and `socks5://` proxies without credentials: FlareSolverr ignores credentials per request. |
| [Plugins](plugins.md) | `proxy_pool`, when the plugin declares it; see [Using a proxy pool](plugins.md#using-a-proxy-pool). |
