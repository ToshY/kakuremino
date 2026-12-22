import socket
import uuid
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import pytest
from pydantic import ValidationError

from kakuremino.config import Config
from kakuremino.core import router as router_module
from kakuremino.core.models import FetchRequest
from kakuremino.core.router import AllEnginesFailed, Router, retry_after
from tests.conftest import Socks5Server

pytestmark = pytest.mark.anyio


@pytest.fixture
def delays(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The retry delays the router asked for; nothing actually waits."""
    recorded: list[float] = []

    async def record(seconds: float) -> None:
        recorded.append(seconds)

    monkeypatch.setattr(router_module, "_sleep", record)
    return recorded


def make_router(engine: dict[str, object], chain: list[str] | None = None) -> Router:
    return Router(
        Config.model_validate(
            {
                "allow_private_targets": True,
                "engines": {
                    "main": {"type": "curl_cffi", **engine},
                    "plain": {"type": "curl_cffi"},
                },
                "routes": [{"hosts": ["*"], "chain": chain or ["main"]}],
            }
        )
    )


def flaky(site: str, failures: int) -> str:
    """A URL that answers 503 (Retry-After: 0) `failures` times, then 200."""
    return f"{site}/flaky/{uuid.uuid4().hex}/{failures}"


def get(url: str, method: str = "GET") -> FetchRequest:
    return FetchRequest.model_validate({"url": url, "method": method})


async def test_retries_until_success(site: str, delays: list[float]) -> None:
    result = await make_router({"retries": 2}).fetch(get(flaky(site, 2)))

    assert result.response.status == 200
    assert [(a.engine, a.status, a.retry) for a in result.attempts] == [
        ("main", 503, 0),
        ("main", 503, 1),
        ("main", 200, 2),
    ]
    assert delays == [0.0, 0.0]  # Retry-After: 0


async def test_next_engine_after_the_retries(site: str, delays: list[float]) -> None:
    result = await make_router({"retries": 2}, chain=["main", "plain"]).fetch(
        get(flaky(site, 3))
    )

    assert [(a.engine, a.status, a.retry) for a in result.attempts] == [
        ("main", 503, 0),
        ("main", 503, 1),
        ("main", 503, 2),
        ("plain", 200, 0),
    ]


async def test_no_retries_by_default(site: str, delays: list[float]) -> None:
    result = await make_router({}).fetch(get(flaky(site, 1)))

    assert [a.status for a in result.attempts] == [503]
    assert delays == []


async def test_retry_after_is_honoured(site: str, delays: list[float]) -> None:
    await make_router({"retries": 1}).fetch(get(f"{site}/rate-limited"))

    assert delays == [7.0]


async def test_backoff_doubles_on_errors(delays: list[float]) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        closed = sock.getsockname()[1]
    with pytest.raises(AllEnginesFailed):
        await make_router({"retries": 2, "backoff": 1.0}).fetch(
            get(f"http://127.0.0.1:{closed}/")
        )

    assert len(delays) == 2
    assert 0.8 <= delays[0] <= 1.2
    assert 1.6 <= delays[1] <= 2.4


async def test_blocked_is_not_retried_unless_asked(
    site: str, delays: list[float]
) -> None:
    default = await make_router({"retries": 2}).fetch(get(f"{site}/protected"))
    asked = await make_router({"retries": 2, "retry_on": ["blocked"]}).fetch(
        get(f"{site}/protected")
    )

    assert [a.status for a in default.attempts] == [403]
    assert [a.status for a in asked.attempts] == [403, 403, 403]


async def test_post_is_not_retried(site: str, delays: list[float]) -> None:
    result = await make_router({"retries": 2}).fetch(get(flaky(site, 1), method="POST"))

    assert [a.status for a in result.attempts] == [503]


async def test_retry_uses_the_next_proxy(
    site: str,
    socks5: Socks5Server,
    delays: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        dead = f"socks5h://127.0.0.1:{sock.getsockname()[1]}"
    live = f"socks5h://127.0.0.1:{socks5.port}"
    router = Router(
        Config.model_validate(
            {
                "allow_private_targets": True,
                "proxy_pools": {
                    # round robin starts at the first proxy: the dead one
                    "vpn": {
                        "sources": [{"urls": [dead, live]}],
                        "rotation": "round_robin",
                    }
                },
                "engines": {
                    "main": {"type": "curl_cffi", "proxy_pool": "vpn", "retries": 1}
                },
                "routes": [{"hosts": ["*"], "chain": ["main"]}],
            }
        )
    )

    result = await router.fetch(get(f"{site}/ok"))

    assert result.response.status == 200
    assert [(a.proxy, a.status) for a in result.attempts] == [(dead, None), (live, 200)]


def test_delays_are_capped() -> None:
    assert router_module._delay(1.0, 0, 120.0) == 30.0  # Retry-After: 120
    assert router_module._delay(10.0, 3, None) == 30.0  # 80 s of backoff


def test_retry_after_parsing() -> None:
    in_a_minute = datetime.now(UTC) + timedelta(seconds=60)

    assert retry_after("120") == 120.0
    assert retry_after(None) is None
    assert retry_after("soon") is None
    assert 55 <= (retry_after(format_datetime(in_a_minute, usegmt=True)) or 0) <= 60
    assert (
        retry_after(format_datetime(datetime(2000, 1, 1, tzinfo=UTC), usegmt=True))
        == 0.0
    )


@pytest.mark.parametrize(
    "settings, error",
    [
        ({"retries": 6}, "retries"),
        ({"retry_on": ["timeouts"]}, "retry_on"),
        ({"backoff": -1}, "backoff"),
    ],
    ids=["retries-over-5", "unknown-retry-on", "negative-backoff"],
)
def test_validation(settings: dict[str, object], error: str) -> None:
    with pytest.raises(ValidationError, match=error):
        Config.model_validate(
            {"engines": {"e": {"type": "curl_cffi", **settings}}, "routes": []}
        )
