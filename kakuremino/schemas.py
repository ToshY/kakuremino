"""The API returns these models and the CLI prints the same ones, so both always answer alike."""

import base64
import re
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, Field, HttpUrl

from kakuremino.config import Config
from kakuremino.core.models import Attempt, FetchResult, HealthCheck
from kakuremino.core.proxy_pool import proxy_label
from kakuremino.core.router import Router


class HealthResponse(BaseModel):
    status: str
    version: str


class AttemptResponse(BaseModel):
    engine: str
    elapsed_ms: int
    status: int | None
    blocked: str | None
    error: str | None
    proxy: str | None = Field(
        default=None, description="Proxy used (from a proxy pool), without credentials."
    )
    retry: int = Field(
        default=0, description="0 for an engine's first try, 1 for its first retry, …"
    )


class EngineInfo(BaseModel):
    name: str
    type: str
    settings: dict[str, Any] = Field(
        description="The engine's settings; secrets (passwords, tokens, keys) hidden."
    )


class RouteInfo(BaseModel):
    hosts: list[str]
    chain: list[str]


class ProxyPoolInfo(BaseModel):
    size: int
    proxies: list[str] = Field(description="The pool's proxies, without credentials.")


class ProxyStatus(BaseModel):
    proxy: str = Field(description="The proxy, without credentials.")
    state: Literal["ok", "benched"]
    benched_seconds: int = Field(
        description="Seconds until the bench ends; 0 when not benched."
    )
    failures: int = Field(description="Consecutive proxy failures; reset by a success.")
    last_error: str | None


class PoolStatus(BaseModel):
    rotation: str
    refusal_scope: str
    pool_benched_seconds: int = Field(
        description="Seconds until a pool-wide bench (login refused, scope pool) ends."
    )
    sticky_hosts: int = Field(description="Target hosts currently stuck to a proxy.")
    proxies: list[ProxyStatus]


class ProxiesResponse(BaseModel):
    pools: dict[str, PoolStatus]


class EnginesResponse(BaseModel):
    engines: list[EngineInfo]
    routes: list[RouteInfo]
    proxy_pools: dict[str, ProxyPoolInfo]


class EngineHealth(BaseModel):
    name: str
    healthy: bool | None = Field(
        description="Whether the engine's own check passed; null when it has none (curl_cffi)."
    )
    error: str | None = None
    elapsed_ms: int | None = None


class EnginesHealthResponse(BaseModel):
    engines: list[EngineHealth]


class RememberedEngine(BaseModel):
    host: str
    route: int = Field(description="The route's index in `routes`.")
    engine: str
    seconds_left: int


class ReusableChallenge(BaseModel):
    host: str
    engine: str = Field(description="The browser engine that solved it.")
    proxy: str | None = Field(
        description="The proxy the reuse goes through, without credentials."
    )
    cookies: list[str] = Field(description="The cookies' names, never their values.")
    seconds_left: int


class HostsResponse(BaseModel):
    remembered: list[RememberedEngine] = Field(
        description="Engines tried first per route and host (routes with `remember`)."
    )
    reusable: list[ReusableChallenge] = Field(
        description="Solved challenges kept per host (engines with `reuse_minutes`)."
    )


class FetchResponse(BaseModel):
    url: str
    status: int
    headers: dict[str, str]
    body: str
    body_encoding: Literal["text", "base64"]
    cookies: list[str] = Field(
        description="Each Set-Cookie header on its own; `headers` joins them, and cookie dates "
        "contain commas."
    )
    engine: str
    blocked: str | None
    attempts: list[AttemptResponse]


class ProbeRequest(BaseModel):
    """What `POST /api/v1/probe` (and `kakuremino probe`) takes."""

    url: HttpUrl
    configured_only: bool = Field(
        default=False,
        description="Only the configured engines, not the extra fingerprints.",
    )
    all: bool = Field(
        default=False,
        description="Try browser engines even when another engine got through.",
    )
    format: Literal["toml", "yaml"] = Field(
        default="toml", description="Format of the suggested config."
    )


class ProbeResult(BaseModel):
    engine: str
    configured: bool = Field(
        description="False for a fingerprint the config doesn't have, tried in addition."
    )
    through: bool = Field(description="An answer below 400 that isn't a block.")
    status: int | None
    blocked: str | None
    error: str | None
    elapsed_ms: int = Field(
        description="Every attempt of the engine, retries included."
    )
    title: str | None = Field(
        description="The page's title, when it got through: a block page the detection "
        "doesn't know also gets through, so check it."
    )
    size: int | None = Field(
        description="The page's size in bytes, when it got through."
    )
    attempts: list[AttemptResponse]


class ProbeRoute(BaseModel):
    hosts: list[str]
    chain: list[str]
    first_engine_through: bool | None = Field(
        description="Whether the route's first engine got through; null when it wasn't tried."
    )


class ProbeResponse(BaseModel):
    url: str
    through: bool = Field(description="Whether any engine got through.")
    results: list[ProbeResult]
    not_tried: list[str] = Field(
        description="Browser engines not tried, because another engine got through."
    )
    route: ProbeRoute | None = Field(description="The route that matches the host now.")
    suggested_chain: list[str] = Field(
        description="Engines that got through: the fastest two others, then a browser engine."
    )
    suggestion: str | None = Field(
        description="A route for the host with that chain (and the engines it needs that "
        "the config doesn't have), in the requested format; null when nothing got through."
    )


def attempt_response(attempt: Attempt) -> AttemptResponse:
    return AttemptResponse(
        engine=attempt.engine,
        elapsed_ms=attempt.elapsed_ms,
        status=attempt.status,
        blocked=attempt.blocked,
        error=attempt.error,
        proxy=attempt.proxy,
        retry=attempt.retry,
    )


def fetch_response(result: FetchResult) -> FetchResponse:
    response = result.response
    body, encoding = encode_body(response.body, response.headers)
    return FetchResponse(
        url=response.url,
        status=response.status,
        headers=response.headers,
        body=body,
        body_encoding=encoding,
        cookies=response.cookies,
        engine=result.engine,
        blocked=result.blocked,
        attempts=[attempt_response(a) for a in result.attempts],
    )


def engines_response(config: Config, router: Router) -> EnginesResponse:
    return EnginesResponse(
        engines=[
            EngineInfo(
                name=name,
                type=engine.type,
                settings=redact(engine.model_dump(mode="json", exclude={"type"})),
            )
            for name, engine in config.engines.items()
        ],
        routes=[RouteInfo(hosts=r.hosts, chain=r.chain) for r in config.routes],
        proxy_pools={
            name: ProxyPoolInfo(
                size=len(pool.current()), proxies=[p.label for p in pool.current()]
            )
            for name, pool in router.pools.items()
        },
    )


def engines_health_response(checks: list[HealthCheck]) -> EnginesHealthResponse:
    return EnginesHealthResponse(
        engines=[
            EngineHealth(
                name=c.engine, healthy=c.healthy, error=c.error, elapsed_ms=c.elapsed_ms
            )
            for c in checks
        ]
    )


def hosts_response(router: Router) -> HostsResponse:
    """Never cookie values."""
    remembered = []
    for (route, host), engine, age in router.memory.entries():
        left = router.config.routes[route].remember_minutes * 60 - age
        if left > 0:
            remembered.append(
                RememberedEngine(
                    host=host, route=route, engine=engine, seconds_left=round(left)
                )
            )
    reusable = [
        ReusableChallenge(
            host=host,
            engine=clearance.engine,
            proxy=proxy_label(clearance.proxy) if clearance.proxy else None,
            cookies=[pair.split("=", 1)[0] for pair in clearance.cookie.split("; ")],
            seconds_left=round(left),
        )
        for host, clearance, left in router.clearances.entries()
    ]
    return HostsResponse(remembered=remembered, reusable=reusable)


def encode_body(
    body: bytes, headers: dict[str, str]
) -> tuple[str, Literal["text", "base64"]]:
    content_type = headers.get("content-type", "")
    is_text = content_type.startswith("text/") or any(
        kind in content_type for kind in ("json", "xml", "javascript")
    )
    if is_text:
        try:
            return body.decode("utf-8"), "text"
        except UnicodeDecodeError:
            pass
    return base64.b64encode(body).decode("ascii"), "base64"


# Setting names (and header or query parameter names) whose values are secrets, in any engine's
# settings (plugins included).
SECRET_SETTING = re.compile(
    r"password|passwd|secret|token|api[_-]?key|credential|authorization|cookie",
    re.IGNORECASE,
)


def redact(value: Any, name: str = "") -> Any:
    """Hide secrets in settings shown by the API or CLI, at any depth: the values of secret-looking
    settings (and headers), and in URLs the password (http://user:***@proxy:8080), a user name used
    as a token without a password (http://***@proxy:8080) and secret-looking query parameters.
    """
    if isinstance(value, dict):
        return {key: redact(item, str(key)) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, name) for item in value]
    if value is not None and SECRET_SETTING.search(name):
        return "***"
    if not isinstance(value, str) or "://" not in value:
        return value
    return _redact_url(value)


def _redact_url(value: str) -> str:
    try:
        parts = urlsplit(value)
    except ValueError:  # Not parseable, so nothing can be shown safely.
        return "***"
    netloc = parts.netloc
    if "@" in netloc:
        userinfo, _, hostport = netloc.rpartition("@")
        user, has_password, password = userinfo.partition(":")
        # With a password, the user name is a name; without one, it's often the token itself.
        netloc = (
            f"{user}:***@{hostport}" if has_password and password else f"***@{hostport}"
        )
    query = parts.query
    if query:
        pairs = parse_qsl(query, keep_blank_values=True)
        if any(SECRET_SETTING.search(key) for key, _ in pairs):
            query = urlencode(
                [(k, "***" if SECRET_SETTING.search(k) else v) for k, v in pairs],
                safe="*",
            )
    return urlunsplit(parts._replace(netloc=netloc, query=query))
