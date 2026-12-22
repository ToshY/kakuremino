from typing import Any

import pytest
from pydantic import ValidationError

from kakuremino.config import Config
from kakuremino.core import engine_memory
from kakuremino.core.engine_memory import EngineMemory
from kakuremino.core.models import FetchRequest
from kakuremino.core.router import Router

pytestmark = pytest.mark.anyio


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(engine_memory, "_now", clock)
    return clock


def config(**route: Any) -> Config:
    # The fake site's /protected lets only Chrome's User-Agent through: plain is blocked (403).
    return Config.model_validate(
        {
            "allow_private_targets": True,
            "engines": {
                "plain": {"type": "curl_cffi"},
                "browser": {"type": "curl_cffi", "impersonate": "chrome"},
            },
            "routes": [{"hosts": ["*"], "chain": ["plain", "browser"], **route}],
        }
    )


async def engines_tried(router: Router, url: str) -> list[str]:
    result = await router.fetch(FetchRequest.model_validate({"url": url}))
    return [attempt.engine for attempt in result.attempts]


async def test_the_engine_that_got_through_goes_first(site: str, clock: Clock) -> None:
    router = Router(config(remember=True))

    assert await engines_tried(router, f"{site}/protected") == ["plain", "browser"]
    assert await engines_tried(router, f"{site}/protected") == ["browser"]


async def test_on_by_default(site: str, clock: Clock) -> None:
    router = Router(config())

    await engines_tried(router, f"{site}/protected")
    assert await engines_tried(router, f"{site}/protected") == ["browser"]


async def test_switched_off(site: str, clock: Clock) -> None:
    router = Router(config(remember=False))

    await engines_tried(router, f"{site}/protected")
    assert await engines_tried(router, f"{site}/protected") == ["plain", "browser"]


async def test_a_blocked_remembered_engine_is_forgotten(
    site: str, clock: Clock
) -> None:
    router = Router(config(remember=True))
    await engines_tried(router, f"{site}/protected")

    # A challenge page blocks every engine: the remembered one first, then the rest in order.
    assert await engines_tried(router, f"{site}/challenge") == ["browser", "plain"]
    assert await engines_tried(router, f"{site}/protected") == ["plain", "browser"]


async def test_expires_from_when_it_was_remembered(site: str, clock: Clock) -> None:
    router = Router(config(remember=True, remember_minutes=60))
    await engines_tried(router, f"{site}/protected")

    clock.now += 30 * 60  # A success halfway doesn't extend the memory.
    assert await engines_tried(router, f"{site}/protected") == ["browser"]
    clock.now += 31 * 60
    assert await engines_tried(router, f"{site}/protected") == ["plain", "browser"]


async def test_an_explicit_chain_ignores_the_memory(site: str, clock: Clock) -> None:
    router = Router(config(remember=True))
    await engines_tried(router, f"{site}/protected")

    result = await router.fetch(
        FetchRequest.model_validate({"url": f"{site}/protected"}), ["plain", "browser"]
    )

    assert [a.engine for a in result.attempts] == ["plain", "browser"]


def test_the_oldest_hosts_are_forgotten_first(
    monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    monkeypatch.setattr(EngineMemory, "MAX_HOSTS", 2)
    memory = EngineMemory()
    for host in ("a.example", "b.example", "c.example"):
        memory.remember((0, host), "browser", 60)

    assert memory.get((0, "a.example"), 60) is None
    assert memory.get((0, "c.example"), 60) == "browser"


@pytest.mark.parametrize("minutes", [0, 1441])
def test_remember_minutes_bounds(minutes: int) -> None:
    with pytest.raises(ValidationError, match="remember_minutes"):
        config(remember=True, remember_minutes=minutes)
