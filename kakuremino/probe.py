"""Which engine gets through to a site: `kakuremino probe <url>` and `POST /api/v1/probe`.

Every configured engine is tried on its own, then a few fingerprints the docs recommend for sites that let
only one kind of client through, then the browser engines, but only when nothing else got through (they're
slow). The answer suggests a route for the host.
"""

import html
import ipaddress
import json
import logging
import re
from typing import Any
from urllib.parse import urlsplit

import yaml

from kakuremino.config import Config
from kakuremino.core.models import FetchRequest
from kakuremino.core.router import Router
from kakuremino.engines.curl_cffi_engine import CurlCffiEngineConfig
from kakuremino.log import fields, safe_url
from kakuremino.schemas import (
    ProbeRequest,
    ProbeResponse,
    ProbeResult,
    ProbeRoute,
    attempt_response,
)

logger = logging.getLogger(__name__)

# Go's TLS fingerprint, which some Akamai-protected sites let through on Firefox impersonation
# (docs/configuration.md, "Sites that need a particular fingerprint").
GO_JA3 = (
    "771,49195-49199-49196-49200-52393-52392-49161-49171-49162-49172-4865-4866-4867,"
    "0-11-65281-23-18-5-10-13-16-43-51,4588-29-23-24-25,0"
)
# Tried in addition to the config, under the names the docs use for them.
EXTRAS: dict[str, dict[str, str]] = {
    "safari": {"type": "curl_cffi", "impersonate": "safari"},
    "mobile": {"type": "curl_cffi", "impersonate": "chrome_android"},
    "firefox_go": {"type": "curl_cffi", "impersonate": "firefox", "ja3": GO_JA3},
}
BROWSER_TYPES = frozenset({"flaresolverr"})
TITLE = re.compile(rb"<title[^>]*>(.*?)</title>", re.DOTALL | re.IGNORECASE)


async def run_probe(router: Router, request: ProbeRequest) -> ProbeResponse:
    config = router.config
    url = str(request.url)
    host = urlsplit(url).hostname or ""
    fetch = FetchRequest(url=request.url)
    browsers = [n for n, e in config.engines.items() if e.type in BROWSER_TYPES]

    results = [
        await _try(router, name, fetch, configured=True)
        for name in config.engines
        if name not in browsers
    ]
    extras = {} if request.configured_only else _extras(config)
    if extras:
        # Their own router: the extras are not part of the config, nor of /engines.
        extra_router = Router(
            Config.model_validate(
                {
                    "allow_private_targets": config.allow_private_targets,
                    "limits": config.limits,
                    "engines": extras,
                    "routes": [],
                }
            )
        )
        for name in extras:
            results.append(await _try(extra_router, name, fetch, configured=False))
    not_tried: list[str] = []
    if request.all or not any(r.through for r in results):
        for name in browsers:
            results.append(await _try(router, name, fetch, configured=True))
    else:
        not_tried = browsers

    chain = _suggested_chain(results, browsers)
    needed = {name: extras[name] for name in chain if name in extras}
    suggestion = (
        _snippet(request.format, needed, _hosts(host), chain) if chain else None
    )
    logger.info(
        "probed",
        extra=fields(
            url=safe_url(url), through=[r.engine for r in results if r.through]
        ),
    )
    return ProbeResponse(
        url=url,
        through=bool(chain),
        results=results,
        not_tried=not_tried,
        route=_current_route(config, host, results),
        suggested_chain=chain,
        suggestion=suggestion,
    )


async def _try(
    router: Router, name: str, request: FetchRequest, configured: bool
) -> ProbeResult:
    result, attempts = await router.try_engine(name, request)
    last = attempts[-1]
    through = (
        result is not None and result.blocked is None and result.response.status < 400
    )
    title = size = None
    if through and result is not None:
        body = result.response.body
        size = len(body)
        match = TITLE.search(body)
        if match:
            text = html.unescape(match.group(1).decode(errors="replace"))
            title = " ".join(text.split())[:100]
    return ProbeResult(
        engine=name,
        configured=configured,
        through=through,
        status=last.status,
        blocked=last.blocked,
        error=last.error,
        elapsed_ms=sum(a.elapsed_ms for a in attempts),
        title=title,
        size=size,
        attempts=[attempt_response(a) for a in attempts],
    )


def _extras(config: Config) -> dict[str, dict[str, str]]:
    """Those the config lacks, by name and by settings."""
    fingerprints = {
        (e.impersonate, e.ja3, e.akamai)
        for e in config.engines.values()
        if isinstance(e, CurlCffiEngineConfig)
    }
    return {
        name: settings
        for name, settings in EXTRAS.items()
        if name not in config.engines
        and (settings.get("impersonate"), settings.get("ja3"), None) not in fingerprints
    }


def _suggested_chain(results: list[ProbeResult], browsers: list[str]) -> list[str]:
    """The two fastest other engines that got through, then the first browser engine that did."""
    others = sorted(
        (r for r in results if r.through and r.engine not in browsers),
        key=lambda r: r.elapsed_ms,
    )
    chain = [r.engine for r in others[:2]]
    chain += [r.engine for r in results if r.through and r.engine in browsers][:1]
    return chain


def _hosts(host: str) -> list[str]:
    """The host patterns for a route: the site and its subdomains for `www.` or a bare domain."""
    try:
        ipaddress.ip_address(host)
        return [host]
    except ValueError:
        pass
    bare = host.removeprefix("www.")
    if bare != host or bare.count(".") == 1:
        return [bare, f"*.{bare}"]
    return [host]


def _snippet(
    fmt: str, engines: dict[str, dict[str, str]], hosts: list[str], chain: list[str]
) -> str:
    note = '# In front of the general route ("*"): routes are matched in order.'
    if fmt == "yaml":
        data: dict[str, Any] = {"routes": [{"hosts": hosts, "chain": chain}]}
        if engines:
            data = {"engines": engines, **data}
        dumped = yaml.safe_dump(
            data, sort_keys=False, default_flow_style=None, width=1000
        )
        return f"{note}\n{dumped}"
    lines: list[str] = []
    for name, settings in engines.items():
        lines.append(f"[engines.{name}]")
        # JSON strings and arrays are valid TOML.
        lines += [f"{key} = {json.dumps(value)}" for key, value in settings.items()]
        lines.append("")
    lines += [note, "[[routes]]", f"hosts = {json.dumps(hosts)}"]
    lines.append(f"chain = {json.dumps(chain)}")
    return "\n".join(lines) + "\n"


def _current_route(
    config: Config, host: str, results: list[ProbeResult]
) -> ProbeRoute | None:
    route = config.route_for(host)
    if route is None:
        return None
    first = next(
        (r for r in results if r.configured and r.engine == route.chain[0]), None
    )
    return ProbeRoute(
        hosts=route.hosts,
        chain=route.chain,
        first_engine_through=first.through if first else None,
    )
