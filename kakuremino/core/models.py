import re
from dataclasses import dataclass, field

from pydantic import BaseModel, Field, HttpUrl, field_validator

# An HTTP header name (RFC 9110 "token"), and the characters a header value must not hold: a line break
# in a value would end the header there and start another one, or another request.
HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
HEADER_VALUE_FORBIDDEN = re.compile(r"[\r\n\0]")


class FetchRequest(BaseModel):
    """A request to fetch a URL through the configured engines."""

    url: HttpUrl
    method: str = Field(default="GET", pattern=r"^[A-Z]+$")
    headers: dict[str, str] = Field(
        default_factory=dict,
        description="Request headers. Content-Length, Transfer-Encoding, Expect and Host are set by "
        "the engine from the request it sends.",
    )
    # str from JSON clients; bytes from the forward proxy, which passes bodies through untouched.
    body: str | bytes | None = None
    timeout: float = Field(default=30, gt=0, le=300, description="Seconds per attempt.")
    follow_redirects: bool = True
    engines: list[str] | None = Field(
        default=None,
        min_length=1,
        description="Engine names to try, in this order, instead of the matching route's chain.",
    )

    @field_validator("headers")
    @classmethod
    def valid_headers(cls, headers: dict[str, str]) -> dict[str, str]:
        for name, value in headers.items():
            if not HEADER_NAME.fullmatch(name):
                raise ValueError(f"invalid header name {name!r}")
            if HEADER_VALUE_FORBIDDEN.search(value):
                raise ValueError(f"header {name!r} holds a line break or NUL character")
        return headers


@dataclass
class EngineResponse:
    """What an engine got back from the target, after following redirects."""

    url: str
    status: int
    # Lower-case names; repeated headers joined with ", " (Set-Cookie included, for display).
    headers: dict[str, str]
    body: bytes
    # Each Set-Cookie value on its own: cookie dates contain commas, so they can't be re-split.
    cookies: list[str] = field(default_factory=list)
    # The User-Agent the target saw, when the engine knows it (FlareSolverr's browser, or one we sent).
    user_agent: str | None = None


@dataclass
class Attempt:
    engine: str
    elapsed_ms: int
    status: int | None = None
    blocked: str | None = None
    error: str | None = None
    # The proxy used, without credentials (engines with a proxy pool only).
    proxy: str | None = None
    # 0 for an engine's first try, 1 for its first retry, and so on.
    retry: int = 0


@dataclass
class HealthCheck:
    engine: str
    # None when the engine has nothing of its own to check (curl_cffi).
    healthy: bool | None
    error: str | None = None
    elapsed_ms: int | None = None


@dataclass
class FetchResult:
    response: EngineResponse
    engine: str
    blocked: str | None
    attempts: list[Attempt] = field(default_factory=list)
    # Credentials included, for reusing a solved challenge through the same exit; never shown or logged.
    proxy_url: str | None = field(default=None, repr=False)
