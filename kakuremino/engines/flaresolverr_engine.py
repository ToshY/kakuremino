"""Engine that delegates to a FlareSolverr-compatible solver (FlareSolverr, Byparr): a real browser."""

import json
import re
from typing import Any, Literal
from urllib.parse import urlsplit

from curl_cffi import CurlOpt
from curl_cffi.requests import AsyncSession
from curl_cffi.requests.exceptions import RequestException
from pydantic import Field, HttpUrl, field_validator, model_validator

from kakuremino.core.cookies import to_set_cookie
from kakuremino.core.detect import BLOCKED_HEADERS
from kakuremino.core.engine import (
    EngineConfigBase,
    EngineError,
    ProxyProblem,
)
from kakuremino.core.models import EngineResponse, FetchRequest
from kakuremino.core.safety import check_target
from kakuremino.log import safe_url

# FlareSolverr's browser takes these proxy schemes per request (and no credentials).
FLARESOLVERR_PROXY_SCHEMES = frozenset({"http", "socks4", "socks5"})


# Seconds the solver may take to answer its health check: Byparr's loads a page in its browser.
HEALTH_TIMEOUT = 15


class FlareSolverrEngineConfig(EngineConfigBase):
    type: Literal["flaresolverr"]
    url: HttpUrl = Field(
        description="Base URL of the solver, e.g. http://flaresolverr:8191."
    )
    timeout: float = Field(
        default=60, gt=0, le=300, description="Seconds the solver may take per request."
    )
    proxy: str | None = Field(
        default=None,
        description="Proxy for the solver's browser: http://, socks4:// or socks5://.",
    )

    # Or a proxy from this pool (`proxy_pools`), chosen per request; it must meet the same rules.
    proxy_pool: str | None = None
    reuse_minutes: int | None = Field(
        default=30,
        ge=0,
        le=1440,
        description=(
            "Reuse a solved challenge's cookies and User-Agent with curl_cffi for this long; 0: don't."
        ),
    )
    # A browser per attempt is heavy: two at a time were faster than ten, with half the memory.
    max_concurrent: int | None = Field(
        default=2,
        ge=0,
        le=100,
        description=(
            "Most attempts of this engine at a time; others wait up to the engine's timeout."
            " 0 or none: no cap."
        ),
    )

    @field_validator("proxy")
    @classmethod
    def supported_proxy(cls, value: str | None) -> str | None:
        if value is None:
            return value
        parts = urlsplit(value)
        if parts.scheme not in FLARESOLVERR_PROXY_SCHEMES or not parts.hostname:
            raise ValueError(
                "proxy must be an http://, socks4:// or socks5:// URL with a host"
            )
        if parts.username or parts.password:
            # FlareSolverr ignores credentials in per-request proxies.
            raise ValueError(
                "FlareSolverr doesn't support proxy credentials per request; use a proxy without "
                "authentication, or set PROXY_URL/PROXY_USERNAME/PROXY_PASSWORD on FlareSolverr"
            )
        return value

    @model_validator(mode="after")
    def one_proxy_setting(self) -> "FlareSolverrEngineConfig":
        if self.proxy and self.proxy_pool:
            raise ValueError("use either proxy or proxy_pool, not both")
        return self


class FlareSolverrEngine:
    def __init__(self, config: FlareSolverrEngineConfig, allow_private_targets: bool):
        self.config = config
        self.allow_private_targets = allow_private_targets

    async def fetch(
        self, request: FetchRequest, proxy: str | None = None
    ) -> EngineResponse:
        """Fetch `request`; `proxy` is the one the router picked from `proxy_pool`."""
        proxy = proxy or self.config.proxy
        url = str(request.url)
        # The browser follows redirects itself, so only the first URL can be checked.
        await check_target(url, self.allow_private_targets)

        payload: dict[str, Any] = {
            "cmd": "request.get",
            "url": url,
            "maxTimeout": int(self.config.timeout * 1000),
        }
        if proxy:
            payload["proxy"] = {"url": proxy}
        if request.method == "POST":
            # FlareSolverr only posts application/x-www-form-urlencoded bodies.
            payload["cmd"] = "request.post"
            body = request.body or ""
            payload["postData"] = (
                body.decode("utf-8") if isinstance(body, bytes) else body
            )
        elif request.method != "GET":
            raise EngineError(
                f"FlareSolverr only supports GET and POST, not {request.method}"
            )

        endpoint = str(self.config.url).rstrip("/") + "/v1"
        try:
            async with AsyncSession() as session:
                # The solver's reply holds the whole page; cap it like the curl_cffi engine does.
                session.curl_options[CurlOpt.MAXFILESIZE_LARGE] = (
                    self.config.max_response_mb * 1024 * 1024
                )
                response = await session.post(
                    endpoint, json=payload, timeout=self.config.timeout + 15
                )
            data = response.json()
        except (RequestException, json.JSONDecodeError) as e:
            raise EngineError(f"FlareSolverr at {safe_url(endpoint)}: {e}") from e
        try:
            return _engine_response(data, url, proxy)
        except (AttributeError, KeyError, TypeError, ValueError) as e:
            # A FlareSolverr-compatible solver answering in an unexpected shape.
            raise EngineError(f"FlareSolverr: unexpected reply ({e!r})") from e

    async def health(self) -> str | None:
        """The solver's own health check (FlareSolverr, Byparr and TRAWL have `/health`):
        None when it answers with a success, otherwise the problem."""
        endpoint = str(self.config.url).rstrip("/") + "/health"
        try:
            async with AsyncSession() as session:
                response = await session.get(endpoint, timeout=HEALTH_TIMEOUT)
        except RequestException as e:
            return f"{safe_url(endpoint)}: {e}"
        if not 200 <= response.status_code < 300:
            return f"{safe_url(endpoint)}: HTTP {response.status_code}"
        return None


# Chrome's own error page ("This site can't be reached"), which FlareSolverr can return as the page with
# status 200 when its browser couldn't load it. Both markers are part of the page's structure, not its
# (translated) text; the error code is in its data.
NETERROR_MARKERS = ('<body class="neterror"', 'id="main-frame-error"')
NETERROR_CODE = re.compile(r'"errorCode":"(ERR_[A-Z_]+)"')
# Error codes that mean the browser's proxy failed, so a pool proxy is benched.
PROXY_ERRORS = (
    "ERR_PROXY_",
    "ERR_TUNNEL_CONNECTION_FAILED",
    "ERR_SOCKS_CONNECTION_FAILED",
)


def _browser_error(page: str, proxy: str | None) -> EngineError | None:
    if not all(marker in page for marker in NETERROR_MARKERS):
        return None
    found = NETERROR_CODE.search(page)
    code = found.group(1) if found else "unknown error"
    problem: ProxyProblem | None = None
    if proxy and code.startswith(PROXY_ERRORS):
        problem = "unreachable"
    return EngineError(
        f"FlareSolverr: the browser couldn't load the page ({code})", problem
    )


def _engine_response(data: Any, url: str, proxy: str | None) -> EngineResponse:
    if data.get("status") != "ok" or "solution" not in data:
        # The message may continue with Chrome's stack trace; the first line says it all.
        message = str(data.get("message") or "no solution").splitlines()[0]
        problem: ProxyProblem | None = None
        if proxy and "ERR_PROXY_CONNECTION_FAILED" in message:
            problem = "unreachable"
        raise EngineError(f"FlareSolverr: {message}", problem)

    solution = data["solution"]
    page = solution.get("response") or ""
    error = _browser_error(page, proxy)
    if error is not None:
        raise error
    headers = {k.lower(): str(v) for k, v in (solution.get("headers") or {}).items()}
    # FlareSolverr returns the rendered page as HTML; its headers are often empty.
    headers.setdefault("content-type", "text/html; charset=utf-8")
    for name in ("content-encoding", "content-length", "transfer-encoding"):
        headers.pop(name, None)
    # Some solvers (Byparr) report the headers of the challenge they solved next to the final
    # page, so these headers would mark a solved page as blocked. A challenge the solver didn't
    # get past is still recognised by its page content.
    for name, _ in BLOCKED_HEADERS:
        headers.pop(name, None)
    return EngineResponse(
        url=solution.get("url") or url,
        status=int(solution.get("status") or 200),
        headers=headers,
        body=page.encode("utf-8"),
        cookies=[
            to_set_cookie(c) for c in solution.get("cookies") or [] if c.get("name")
        ],
        user_agent=solution.get("userAgent") or None,
    )
