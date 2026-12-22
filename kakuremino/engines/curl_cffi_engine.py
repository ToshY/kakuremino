"""Engine backed by curl_cffi: libcurl, optionally impersonating a browser's TLS/HTTP2 fingerprint."""

import typing
import warnings
from typing import Literal
from urllib.parse import urljoin, urlsplit

from curl_cffi import CurlError, CurlOpt
from curl_cffi.requests import AsyncSession, Response
from curl_cffi.requests.impersonate import BrowserTypeLiteral
from curl_cffi.utils import CurlCffiWarning
from pydantic import Field, field_validator, model_validator

from kakuremino.core.engine import (
    EngineConfigBase,
    EngineError,
    ProxyProblem,
)
from kakuremino.core.models import EngineResponse, FetchRequest
from kakuremino.core.proxy_pool import check_proxy_url
from kakuremino.core.safety import (
    TargetNotAllowed,
    check_target,
    is_public_address,
    normalize_url,
)

BROWSERS = frozenset(typing.get_args(BrowserTypeLiteral))

# Overriding the impersonated JA3/HTTP2 fingerprint is what the `ja3`/`akamai` options are for.
warnings.filterwarnings(
    "ignore", message="JA3 fingerprint was altered", category=CurlCffiWarning
)
warnings.filterwarnings(
    "ignore", message="Akamai fingerprint was altered", category=CurlCffiWarning
)
MAX_REDIRECTS = 10
REDIRECT_STATUSES = {301, 302, 303, 307, 308}

# With header_policy "engine", these client headers are dropped so the impersonated browser's
# own headers are sent: a User-Agent that doesn't match the TLS fingerprint gets blocked.
BROWSER_HEADERS = ("user-agent", "accept", "accept-language", "accept-encoding")
BROWSER_HEADER_PREFIXES = ("sec-ch-", "sec-fetch-")

# The engine already decoded the body, so these no longer describe it.
DROPPED_RESPONSE_HEADERS = {"content-encoding", "content-length", "transfer-encoding"}

# Never forwarded to a different origin on redirect.
CREDENTIAL_HEADERS = {"authorization", "cookie", "proxy-authorization"}

# curl sets these from the request it sends; a caller's own value could disagree with the body (a
# request smuggled past the target's front end) or name another host than the one checked.
FRAMING_HEADERS = {"content-length", "transfer-encoding", "expect", "host"}


class CurlCffiEngineConfig(EngineConfigBase):
    type: Literal["curl_cffi"] = "curl_cffi"
    impersonate: str | None = None
    header_policy: Literal["engine", "passthrough"] = "engine"
    verify: bool = True
    # Send requests through this proxy (http://, https://, socks5://, socks5h://), e.g. ja3proxy.
    proxy: str | None = None
    # Or through a proxy from this pool (`proxy_pools` in the config), chosen per request.
    proxy_pool: str | None = None
    # Override the TLS (JA3) and HTTP/2 (Akamai) fingerprints; the rest of `impersonate` stays.
    ja3: str | None = Field(default=None, pattern=r"^\d+,[\d-]*,[\d-]*,[\d-]*,[\d-]*$")
    akamai: str | None = None

    @field_validator("proxy")
    @classmethod
    def proxy_url(cls, value: str | None) -> str | None:
        return value if value is None else check_proxy_url(value)

    @field_validator("impersonate")
    @classmethod
    def known_browser(cls, value: str | None) -> str | None:
        if value is not None and value not in BROWSERS:
            raise ValueError(
                f"unknown browser {value!r}; use e.g. chrome, firefox, safari, edge "
                "or a versioned target such as chrome142"
            )
        return value

    @model_validator(mode="after")
    def one_proxy_setting(self) -> "CurlCffiEngineConfig":
        if self.proxy and self.proxy_pool:
            raise ValueError("use either proxy or proxy_pool, not both")
        return self


class CurlCffiEngine:
    def __init__(self, config: CurlCffiEngineConfig, allow_private_targets: bool):
        self.config = config
        self.allow_private_targets = allow_private_targets

    async def fetch(
        self, request: FetchRequest, proxy: str | None = None
    ) -> EngineResponse:
        """Fetch `request`; `proxy` is the one the router picked from `proxy_pool`."""
        proxy = proxy or self.config.proxy
        url = str(request.url)
        method = request.method
        body = request.body
        headers = self._request_headers(request.headers)

        # One session per fetch, so cookies never leak between callers; those set along the
        # redirects count, as in a browser.
        cookies: list[str] = []
        async with AsyncSession() as session:
            # curl stops a transfer as soon as it passes this, not after downloading it all.
            session.curl_options[CurlOpt.MAXFILESIZE_LARGE] = (
                self.config.max_response_mb * 1024 * 1024
            )
            for _ in range(MAX_REDIRECTS + 1):
                response = await self._send(
                    session, url, method, headers, body, request, proxy
                )
                location = response.headers.get("location")
                items = response.headers.multi_items()
                cookies += [v for k, v in items if k.lower() == "set-cookie" and v]
                if (
                    not request.follow_redirects
                    or response.status_code not in REDIRECT_STATUSES
                    or not location
                ):
                    return EngineResponse(
                        url=url,
                        status=response.status_code,
                        headers=_response_headers(items),
                        body=response.content,
                        cookies=cookies,
                        user_agent=_user_agent(headers),
                    )

                next_url = _redirect_url(url, location)
                if _origin(next_url) != _origin(url):
                    headers = {
                        k: v
                        for k, v in headers.items()
                        if k.lower() not in CREDENTIAL_HEADERS
                    }
                if response.status_code == 303 or (
                    response.status_code in (301, 302) and method == "POST"
                ):
                    method, body = "GET", None
                url = next_url

        raise EngineError(f"more than {MAX_REDIRECTS} redirects")

    async def _send(
        self,
        session: AsyncSession,
        url: str,
        method: str,
        headers: dict[str, str],
        body: str | bytes | None,
        request: FetchRequest,
        proxy: str | None,
    ) -> Response:
        # Checked on every hop: a public page can redirect to a private address.
        target = await check_target(url, self.allow_private_targets)
        if target.address is not None:
            # Pin the connection to the checked address. AsyncSession only takes curl options
            # per session; the session belongs to this fetch, so updating it per hop is safe.
            address = f"[{target.address}]" if ":" in target.address else target.address
            pinned = session.curl_options.setdefault(CurlOpt.RESOLVE, [])
            pinned.append(f"{target.host}:{target.port}:{address}")

        try:
            response = await session.request(
                method,  # type: ignore[arg-type]  # curl_cffi types it as a Literal of methods
                url,
                headers=headers,
                data=body,
                timeout=request.timeout,
                allow_redirects=False,
                # Checked against curl_cffi's targets (BROWSERS); it types them as a Literal.
                impersonate=self.config.impersonate,  # type: ignore[arg-type]
                verify=self.config.verify,
                proxy=proxy,
                ja3=self.config.ja3,
                akamai=self.config.akamai,
            )
        except CurlError as e:
            # RequestException is a CurlError; a URL curl refuses ("Bad hostname") raises a plain one.
            raise EngineError(str(e), _proxy_problem(e) if proxy else None) from e
        # Without a proxy, curl connected itself: to the pinned address, or, should the pin not apply,
        # to one it resolved. Not necessarily the address just checked: DNS round robin and a connection
        # reused from an earlier hop give another public one. It must never be a non-public one.
        if (
            target.address is not None
            and proxy is None
            and not _is_public_ip(response.primary_ip)
        ):
            raise TargetNotAllowed(f"{target.host} was reached at a non-public address")
        return response

    def _request_headers(self, headers: dict[str, str]) -> dict[str, str]:
        headers = {k: v for k, v in headers.items() if k.lower() not in FRAMING_HEADERS}
        if (
            self.config.header_policy == "passthrough"
            or self.config.impersonate is None
        ):
            return headers
        return {
            k: v
            for k, v in headers.items()
            if k.lower() not in BROWSER_HEADERS
            and not k.lower().startswith(BROWSER_HEADER_PREFIXES)
        }


def _redirect_url(url: str, location: str) -> str:
    """The next hop, written as the check and curl both read it (see `normalize_url`)."""
    try:
        joined = urljoin(url, location)
    except ValueError as e:
        # A malformed authority, such as an IPv4 address in brackets.
        raise TargetNotAllowed("redirect to an invalid URL") from e
    return normalize_url(joined)


def _is_public_ip(address: str) -> bool:
    try:
        return is_public_address(address)
    except ValueError:  # curl didn't say: refused, not waved through
        return False


def _proxy_problem(error: CurlError) -> ProxyProblem | None:
    code = getattr(error, "code", None)
    message = str(error)
    # 5: couldn't resolve the proxy; 7 "over proxy": couldn't connect to it.
    if code == 5 or (code == 7 and "over proxy" in message):
        return "unreachable"
    # A SOCKS5 login refusal, or an HTTP proxy's 407 on CONNECT.
    if "rejected by the SOCKS5 server" in message or "response 407" in message:
        return "refused"
    # Anything else (timeouts, a SOCKS reply about the target) may be the target's fault.
    return None


def _user_agent(headers: dict[str, str]) -> str | None:
    """The User-Agent we sent ourselves; None when curl_cffi's impersonation supplied it."""
    return next((v for k, v in headers.items() if k.lower() == "user-agent"), None)


def _origin(url: str) -> tuple[str, str | None, int | None]:
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port


def _response_headers(items: list[tuple[str, str | None]]) -> dict[str, str]:
    merged: dict[str, str] = {}
    for name, value in items:
        key = name.lower()
        if key in DROPPED_RESPONSE_HEADERS or value is None:
            continue
        merged[key] = f"{merged[key]}, {value}" if key in merged else value
    return merged
