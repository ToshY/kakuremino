"""One browser solve per host at a time (engines with `reuse_minutes`), and `max_concurrent` per engine."""

import asyncio
from collections.abc import Callable
from typing import Any

import anyio
import pytest
from pydantic import ValidationError

from kakuremino.config import Config
from kakuremino.core import router as router_module
from kakuremino.core.engine import Engine, EngineError
from kakuremino.core.models import EngineResponse, FetchRequest, FetchResult
from kakuremino.core.router import AllEnginesFailed, Router

pytestmark = pytest.mark.anyio

HOST = "127.0.0.1"


class Gate:
    """Wraps an engine: counts its calls and holds each until `open` is set; the first `fail`
    calls then fail."""

    def __init__(self, engine: Engine, fail: int = 0) -> None:
        self.engine = engine
        self.fail = fail
        self.calls = 0
        self.open = asyncio.Event()

    async def fetch(self, request: FetchRequest) -> EngineResponse:
        self.calls += 1
        call = self.calls
        await self.open.wait()
        if call <= self.fail:
            raise EngineError("solver down")
        return await self.engine.fetch(request)


def gated_router(
    site: str, chain: tuple[str, ...] = ("solver",), fail: int = 0, **solver: Any
) -> tuple[Router, Gate]:
    """A router whose `solver` (the fake FlareSolverr) is held by a gate; `plain` is curl_cffi.

    The solver starts without reuse and without a cap (0 for both, not their defaults), so each test
    switches on only what it tests.
    """
    settings = {"reuse_minutes": 0, "max_concurrent": 0, **solver}
    config = Config.model_validate(
        {
            "allow_private_targets": True,
            "engines": {
                "solver": {"type": "flaresolverr", "url": site, **settings},
                "plain": {"type": "curl_cffi"},
            },
            "routes": [{"hosts": ["*"], "chain": list(chain)}],
        }
    )
    router = Router(config)
    gate = Gate(router.engines["solver"], fail)
    router.engines["solver"] = gate
    return router, gate


async def until(check: Callable[[], bool]) -> None:
    with anyio.fail_after(5):
        while not check():
            await asyncio.sleep(0.01)


def fetch(router: Router, url: str) -> "asyncio.Task[FetchResult]":
    return asyncio.create_task(router.fetch(FetchRequest.model_validate({"url": url})))


def engines(result: FetchResult) -> list[str]:
    return [attempt.engine for attempt in result.attempts]


async def test_parallel_requests_for_a_host_share_one_solve(site: str) -> None:
    router, gate = gated_router(site, reuse_minutes=30)

    tasks = [fetch(router, f"{site}/needs-clearance") for _ in range(5)]
    await until(lambda: router.solving._users.get(HOST) == 5)
    assert gate.calls == 1
    gate.open.set()
    results = await asyncio.gather(*tasks)

    assert gate.calls == 1
    assert engines(results[0]) == ["solver"]
    assert all(engines(result) == ["solver (reused)"] for result in results[1:])
    assert all(r.response.body == b"<html>real page</html>" for r in results[1:])
    assert len(router.solving) == 0  # No lock is left behind.


async def test_after_a_failed_solve_the_next_request_solves(site: str) -> None:
    router, gate = gated_router(site, fail=1, reuse_minutes=30)

    tasks = [fetch(router, f"{site}/needs-clearance") for _ in range(3)]
    await until(lambda: router.solving._users.get(HOST) == 3)
    gate.open.set()
    results = await asyncio.gather(*tasks, return_exceptions=True)

    assert isinstance(results[0], AllEnginesFailed)
    assert not isinstance(results[1], BaseException)
    assert not isinstance(results[2], BaseException)
    assert engines(results[1]) == ["solver"]
    assert engines(results[2]) == ["solver (reused)"]
    assert gate.calls == 2


async def test_different_hosts_dont_wait_for_each_other(site: str) -> None:
    router, gate = gated_router(site, reuse_minutes=30)
    other = site.replace(HOST, "localhost")

    tasks = [fetch(router, f"{site}/needs-clearance"), fetch(router, f"{other}/ok")]
    await until(lambda: gate.calls == 2)
    gate.open.set()
    await asyncio.gather(*tasks)


async def test_without_reuse_minutes_every_request_solves(site: str) -> None:
    router, gate = gated_router(site)

    tasks = [fetch(router, f"{site}/needs-clearance") for _ in range(3)]
    await until(lambda: gate.calls == 3)
    assert len(router.solving) == 0
    gate.open.set()
    await asyncio.gather(*tasks)


async def test_waiting_for_a_solve_gives_up_after_the_engines_timeout(
    site: str,
) -> None:
    router, gate = gated_router(
        site, chain=("solver", "plain"), reuse_minutes=30, timeout=0.2
    )

    first = fetch(router, f"{site}/needs-clearance")
    await until(lambda: gate.calls == 1)
    second = await router.fetch(FetchRequest.model_validate({"url": f"{site}/ok"}))

    waited, answered = second.attempts
    assert waited.engine == "solver"
    assert waited.error == "waited 0.2 s for another request's solve of this host"
    assert answered.engine == "plain"
    assert second.response.body == b"<html>real page</html>"
    assert len(router.solving) == 1  # Only the first request's.
    gate.open.set()
    await first
    assert len(router.solving) == 0


async def test_max_concurrent_lets_one_attempt_run_at_a_time(site: str) -> None:
    router, gate = gated_router(
        site, chain=("solver", "plain"), max_concurrent=1, timeout=0.2, retries=2
    )

    first = fetch(router, f"{site}/ok")
    await until(lambda: gate.calls == 1)
    second = await router.fetch(FetchRequest.model_validate({"url": f"{site}/ok"}))

    busy, answered = second.attempts  # Waiting for a slot isn't retried.
    assert busy.engine == "solver"
    assert busy.error == "all 1 slots busy for 0.2 s"
    assert answered.engine == "plain"
    assert gate.calls == 1
    gate.open.set()
    assert engines(await first) == ["solver"]


async def test_gauges_show_busy_and_waiting_attempts(site: str) -> None:
    router, gate = gated_router(site, max_concurrent=1)

    tasks = [fetch(router, f"{site}/ok") for _ in range(2)]
    await until(lambda: router.slots["solver"].waiting == 1)
    text = router.metrics_text("1.0.0")
    assert 'kakuremino_engine_busy{engine="solver"} 1' in text
    assert 'kakuremino_engine_waiting{engine="solver"} 1' in text
    assert 'engine="plain"} ' not in text.split("kakuremino_engine_busy", 1)[1]

    gate.open.set()
    await asyncio.gather(*tasks)
    text = router.metrics_text("1.0.0")
    assert 'kakuremino_engine_busy{engine="solver"} 0' in text
    assert 'kakuremino_engine_waiting{engine="solver"} 0' in text


async def test_no_gauges_without_max_concurrent(site: str) -> None:
    router, _ = gated_router(site)

    assert "kakuremino_engine_busy" not in router.metrics_text("1.0.0")
    assert "kakuremino_engine_waiting" not in router.metrics_text("1.0.0")


async def test_a_retry_frees_its_slot_during_the_backoff(
    site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    router, gate = gated_router(site, fail=1, max_concurrent=1, retries=1)
    busy_while_sleeping: list[int] = []

    async def sleep(seconds: float) -> None:
        busy_while_sleeping.append(router.slots["solver"].busy)

    monkeypatch.setattr(router_module, "_sleep", sleep)
    gate.open.set()
    result = await router.fetch(FetchRequest.model_validate({"url": f"{site}/ok"}))

    assert [a.error for a in result.attempts] == ["solver down", None]
    assert busy_while_sleeping == [0]


def test_only_browser_engines_are_capped_by_default(site: str) -> None:
    config = Config.model_validate(
        {
            "engines": {
                "solver": {"type": "flaresolverr", "url": site},
                "plain": {"type": "curl_cffi"},
                "uncapped": {"type": "flaresolverr", "url": site, "max_concurrent": 0},
            }
        }
    )

    assert {name: slots.size for name, slots in Router(config).slots.items()} == {
        "solver": 2
    }


@pytest.mark.parametrize("value", [-1, 101])
@pytest.mark.parametrize("engine", ["curl_cffi", "flaresolverr"])
def test_max_concurrent_is_between_0_and_100(engine: str, value: int) -> None:
    settings: dict[str, Any] = {"type": engine, "max_concurrent": value}
    if engine == "flaresolverr":
        settings["url"] = "http://flaresolverr:8191"

    with pytest.raises(ValidationError, match="max_concurrent"):
        Config.model_validate({"engines": {"engine": settings}})
