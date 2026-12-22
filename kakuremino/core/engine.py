"""The engine interface. Plugins implement these too (see engines/registry.py)."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from kakuremino.core.models import EngineResponse, FetchRequest

ProxyProblem = Literal["unreachable", "refused"]


class EngineError(Exception):
    """The engine could not get a response (connection error, timeout, too many redirects).

    `proxy_problem` says the upstream proxy itself was at fault (`unreachable`: down or unknown;
    `refused`: it rejected the login), so a proxy pool can bench it. None: not the proxy, or unknown.
    """

    def __init__(self, message: str, proxy_problem: ProxyProblem | None = None):
        super().__init__(message)
        self.proxy_problem = proxy_problem


class Engine(Protocol):
    async def fetch(self, request: FetchRequest) -> EngineResponse: ...


RetryOn = Literal["error", "rate_limited", "blocked"]
DEFAULT_RETRY_ON: tuple[RetryOn, ...] = ("error", "rate_limited")

DEFAULT_MAX_RESPONSE_MB = 64


class EngineConfigBase(BaseModel):
    """Base for an engine's settings; subclasses narrow `type` to `Literal["<name>"]`.

    The retry settings and `max_concurrent` apply to every engine; the router handles them.
    """

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    type: str
    max_response_mb: int = Field(
        default=DEFAULT_MAX_RESPONSE_MB,
        ge=1,
        le=4096,
        description=(
            "Largest response this engine downloads, in MB (1024 × 1024 bytes);"
            " larger transfers are stopped and fail."
        ),
    )
    retries: int = Field(
        default=0, ge=0, le=5, description="Extra tries before the next engine."
    )
    retry_on: list[RetryOn] = Field(
        default_factory=lambda: list(DEFAULT_RETRY_ON),
        description="error: no response; rate_limited: 429, or 503 with Retry-After; "
        "blocked: any other blocked response.",
    )
    backoff: float = Field(
        default=1.0,
        ge=0,
        le=30,
        description="Seconds before the first retry; doubles per retry (Retry-After wins).",
    )
    max_concurrent: int | None = Field(
        default=None,
        ge=0,
        le=100,
        description=(
            "Most attempts of this engine at a time; others wait up to the engine's timeout."
            " 0 or none: no cap."
        ),
    )


@dataclass(frozen=True)
class EngineType[ConfigT: EngineConfigBase]:
    """An engine type: its settings model and how to build an engine from them.

    `create(config, allow_private_targets)` returns the engine. Engines must refuse non-public
    targets with `core.safety.check_target(url, allow_private_targets)` before connecting.
    """

    config: type[ConfigT]
    create: Callable[[ConfigT, bool], Engine]
