# VPN and proxy providers

Kakuremino's [proxy pools](proxy-pools.md) work with any HTTP, HTTPS, SOCKS4 or SOCKS5 proxy. Which
[source](proxy-pools.md#sources) fits depends on how a provider publishes its proxies:

| The provider gives you | Source |
|---|---|
| a list of proxy addresses, or one address per city/country | `urls` |
| one hostname that resolves to many proxy servers | `dns` |
| a list of proxies, often as a download link | `list` |
| NordVPN's server list | `nordvpn` |
| a VPN connection only, no proxy | a [Gluetun](#vpns-without-a-proxy-gluetun) container, used as an `urls` proxy |

## VPN providers with a proxy

These providers run SOCKS5 (and sometimes HTTP) proxies you can use without their VPN app. They usually
have **separate proxy credentials**, generated in your account, not your account login. Set them on the
pool as [`username` and `password`](proxy-pools.md#credentials).

| Provider | Proxy | How to configure it |
|---|---|---|
| NordVPN | SOCKS5 (port 1080, few countries) and HTTPS (port 89, about 150 countries), both with the "service credentials" | `nordvpn` source, with `protocol: https` for the HTTPS servers; see [the nordvpn source](proxy-pools.md#the-nordvpn-source) |
| Private Internet Access | SOCKS5, port 1080, Netherlands only | `dns: socks5://proxy-nl.privateinternetaccess.com:1080` (one name, many servers); see [the dns source](proxy-pools.md#the-dns-source) |
| TorGuard | SOCKS5 (ports 1080, 1085, 1090) and HTTP (port 8080) | `dns: socks5://proxy.torguard.org:1080` |
| PrivateVPN | SOCKS5 (port 1080) and HTTP (port 8080) | a `dns` list with the city hostnames from their server list (e.g. `socks5://se-sto.pvdata.host:1080`); see [the dns source](proxy-pools.md#the-dns-source) |
| IPVanish | SOCKS5, port 1080, in a few dozen cities at most (mostly in the US) | `urls` with the per-city hostnames listed in your IPVanish account |
| PrivadoVPN | SOCKS5, in a few locations | `urls` with the proxy addresses listed in your PrivadoVPN account |

Provider offerings change; this overview was checked in December 2026.

## Proxy services

Residential and data-centre proxy services (such as Oxylabs, Webshare, Bright Data, IPRoyal or Decodo) usually
give you one **gateway address** that changes the exit IP by itself; country or "sticky session" options go
in the username. Use it as a pool with one URL:

=== "`kakuremino.toml`"

    ```toml
    [proxy_pools.residential]
    username = "env://PROXY_SERVICE_USER"   # including the service's options, e.g. a country code
    password = "env://PROXY_SERVICE_PASS"

    [[proxy_pools.residential.sources]]
    urls = ["http://gateway.proxy-service.example:7777"]
    ```

=== "`kakuremino.yaml`"

    ```yaml
    proxy_pools:
      residential:
        username: env://PROXY_SERVICE_USER   # including the service's options, e.g. a country code
        password: env://PROXY_SERVICE_PASS
        sources:
          - urls: ["http://gateway.proxy-service.example:7777"]
    ```

Others give you a **list of proxies**, often as a download link (Webshare, for example). Use it as a
[`list` source](proxy-pools.md#the-list-source), which reads the list again every `refresh_minutes`:

=== "`kakuremino.toml`"

    ```toml
    [[proxy_pools.datacenter.sources]]
    list = "env://PROXY_LIST_URL"     # the service's download link
    ```

=== "`kakuremino.yaml`"

    ```yaml
    proxy_pools:
      datacenter:
        sources:
          - list: env://PROXY_LIST_URL     # the service's download link
    ```

## VPNs without a proxy: Gluetun

Many VPN providers offer no proxy you can use directly (for example Proton VPN, ExpressVPN, Surfshark,
PureVPN, AirVPN, and Windscribe, which stopped its SOCKS5 servers in 2022), or only inside their VPN tunnel
(Mullvad, IVPN, hide.me). [Gluetun](https://github.com/qdm12/gluetun-wiki)
connects to the VPN of your choice in a container (about 22 built-in providers, plus any provider through
your own OpenVPN or WireGuard configuration) and offers an **HTTP proxy** whose traffic leaves through the
VPN. Kakuremino then uses it like any other proxy, so you choose per engine and per route whether the VPN
is used.

```yaml title="compose.yaml"
services:
  gluetun:
    image: qmcgaw/gluetun:v3
    cap_add: [NET_ADMIN]
    devices:
      - /dev/net/tun:/dev/net/tun
    environment:
      VPN_SERVICE_PROVIDER: nordvpn        # or another provider, such as mullvad, protonvpn or surfshark
      VPN_TYPE: wireguard
      WIREGUARD_PRIVATE_KEY: ${VPN_WIREGUARD_PRIVATE_KEY}
      SERVER_COUNTRIES: Switzerland
      HTTPPROXY: "on"
      HTTPPROXY_STEALTH: "on"              # don't add X-Forwarded-For to plain-HTTP requests
      HTTPPROXY_USER: kakuremino
      HTTPPROXY_PASSWORD: ${GLUETUN_PROXY_PASSWORD}

  kakuremino:
    image: ghcr.io/toshy/kakuremino:1
    environment:
      KAKUREMINO_CONFIG: /config/kakuremino.yaml
      GLUETUN_PROXY_PASSWORD: ${GLUETUN_PROXY_PASSWORD}
    volumes:
      - ./kakuremino.yaml:/config/kakuremino.yaml:ro
```

=== "`kakuremino.toml`"

    ```toml
    [engines]
    direct = { type = "curl_cffi", impersonate = "chrome" }

    [engines.via_vpn]
    type = "curl_cffi"
    impersonate = "chrome"
    proxy = "http://kakuremino:${GLUETUN_PROXY_PASSWORD}@gluetun:8888"

    [[routes]]
    hosts = ["*"]
    chain = ["direct", "via_vpn"]   # the VPN only when the direct attempt is blocked
    ```

=== "`kakuremino.yaml`"

    ```yaml
    engines:
      direct: { type: curl_cffi, impersonate: chrome }
      via_vpn:
        type: curl_cffi
        impersonate: chrome
        proxy: "http://kakuremino:${GLUETUN_PROXY_PASSWORD}@gluetun:8888"
    routes:
      - hosts: ["*"]
        chain: [direct, via_vpn]   # the VPN only when the direct attempt is blocked
    ```

- **Credentials:** use the credentials Gluetun's wiki lists for your provider. These are often not the
  provider's proxy credentials: NordVPN, for example, needs a WireGuard private key (or separate OpenVPN
  credentials); its SOCKS5 service credentials are refused for OpenVPN.
- **Fingerprint:** for HTTPS, Gluetun only forwards the encrypted connection, so the target still sees
  Kakuremino's browser impersonation. Only the IP address changes. (Tested: the TLS fingerprint was
  identical with and without Gluetun.)
- **One container, one exit IP.** For several exit IPs, run several Gluetun containers in one pool (see
  below).
- **FlareSolverr engine:** it can use Gluetun too, but only without `HTTPPROXY_USER`/`HTTPPROXY_PASSWORD`,
  because FlareSolverr ignores proxy credentials per request. Keep such a Gluetun on a private network.
- Gluetun's SOCKS5 proxy currently only exists in its `:latest` image; the HTTP proxy works the same for
  Kakuremino.

### Several Gluetun containers in one pool

One Gluetun container per country (or server), all in one [proxy pool](proxy-pools.md): rotation, retries
and [cooldowns](proxy-pools.md#cooldowns) then work across the VPN exits. YAML anchors keep the shared
settings in one place:

```yaml title="compose.yaml"
x-gluetun: &gluetun
  image: qmcgaw/gluetun:v3
  cap_add: [NET_ADMIN]
  devices:
    - /dev/net/tun:/dev/net/tun

x-gluetun-environment: &gluetun-environment
  VPN_SERVICE_PROVIDER: protonvpn       # your provider's settings, as in Gluetun's wiki
  VPN_TYPE: wireguard
  WIREGUARD_PRIVATE_KEY: ${VPN_WIREGUARD_PRIVATE_KEY}
  HTTPPROXY: "on"
  HTTPPROXY_STEALTH: "on"
  HTTPPROXY_USER: kakuremino
  HTTPPROXY_PASSWORD: ${GLUETUN_PROXY_PASSWORD}

services:
  gluetun-ch:
    <<: *gluetun
    environment:
      <<: *gluetun-environment
      SERVER_COUNTRIES: Switzerland

  gluetun-se:
    <<: *gluetun
    environment:
      <<: *gluetun-environment
      SERVER_COUNTRIES: Sweden
```

=== "`kakuremino.toml`"

    ```toml
    [proxy_pools.vpn]
    username = "kakuremino"
    password = "${GLUETUN_PROXY_PASSWORD}"

    [[proxy_pools.vpn.sources]]
    urls = ["http://gluetun-ch:8888", "http://gluetun-se:8888"]

    [engines]
    direct = { type = "curl_cffi", impersonate = "chrome" }
    via_vpn = { type = "curl_cffi", impersonate = "chrome", proxy_pool = "vpn" }

    [[routes]]
    hosts = ["*"]
    chain = ["direct", "via_vpn"]
    ```

=== "`kakuremino.yaml`"

    ```yaml
    proxy_pools:
      vpn:
        username: kakuremino
        password: ${GLUETUN_PROXY_PASSWORD}
        sources:
          - urls: ["http://gluetun-ch:8888", "http://gluetun-se:8888"]

    engines:
      direct: { type: curl_cffi, impersonate: chrome }
      via_vpn: { type: curl_cffi, impersonate: chrome, proxy_pool: vpn }

    routes:
      - hosts: ["*"]
        chain: [direct, via_vpn]
    ```

## IP reputation: VPN addresses can do worse

Many sites sit behind a bot-protection or CDN service (such as Cloudflare, Akamai or DataDome). Besides the
browser fingerprint, these services score the visitor's **IP address**, and addresses of VPN providers,
data centres and shared proxy services are often known and score badly. So a site that works from your own
connection can still block you through a VPN or proxy, even with a perfect fingerprint. That's decided by
the site's protection, not by Kakuremino or the proxy.

What helps:

- **Use proxies only where needed:** put the direct engine first and the proxy engine as a fallback in the
  route's chain, or give such sites a route without the proxy.
- **Try other exits:** other countries or servers of the same provider, or a pool with `retries` and
  `blocked` in `retry_on`, so a blocked attempt is retried through another IP.
- **Residential proxies** usually score better than VPN or data-centre addresses.
