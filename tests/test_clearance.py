import logging
from typing import Any

import pytest

from kakuremino.config import Config
from kakuremino.core import clearance as clearance_module
from kakuremino.core.clearance import ClearanceStore
from kakuremino.core.models import FetchRequest
from kakuremino.core.router import Router
from tests.conftest import FakeSite

pytestmark = pytest.mark.anyio


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(clearance_module, "_now", clock)
    return clock


def config(site: str, pool: bool = False, **solver: Any) -> Config:
    # The fake solver answers with a cf_clearance=token cookie and its User-Agent; the fake
    # site's /needs-clearance lets through only requests with both.
    engine = {"type": "flaresolverr", "url": site, **solver}
    data: dict[str, Any] = {
        "allow_private_targets": True,
        "engines": {"solver": engine},
        "routes": [{"hosts": ["*"], "chain": ["solver"]}],
    }
    if pool:
        data["proxy_pools"] = {"vpn": {"sources": [{"urls": [site]}]}}
        engine["proxy_pool"] = "vpn"
    return Config.model_validate(data)


async def fetch(router: Router, url: str, method: str = "GET") -> list[str]:
    result = await router.fetch(
        FetchRequest.model_validate({"url": url, "method": method})
    )
    return [attempt.engine for attempt in result.attempts]


async def test_a_solved_challenge_is_reused(site: str, clock: Clock) -> None:
    router = Router(config(site, reuse_minutes=30))

    assert await fetch(router, f"{site}/needs-clearance") == ["solver"]
    solves = len(FakeSite.solver_payloads)
    result = await router.fetch(
        FetchRequest.model_validate({"url": f"{site}/needs-clearance"})
    )

    assert [a.engine for a in result.attempts] == ["solver (reused)"]
    assert result.response.body == b"<html>real page</html>"
    assert len(FakeSite.solver_payloads) == solves


async def test_on_by_default_for_30_minutes(site: str, clock: Clock) -> None:
    router = Router(config(site))

    await fetch(router, f"{site}/needs-clearance")
    assert await fetch(router, f"{site}/needs-clearance") == ["solver (reused)"]
    clock.now += 31 * 60
    assert await fetch(router, f"{site}/needs-clearance") == ["solver"]


async def test_zero_switches_it_off(site: str, clock: Clock) -> None:
    router = Router(config(site, reuse_minutes=0))

    await fetch(router, f"{site}/needs-clearance")
    assert await fetch(router, f"{site}/needs-clearance") == ["solver"]


async def test_a_blocked_reuse_is_dropped_and_the_browser_solves_again(
    site: str, clock: Clock
) -> None:
    router = Router(config(site, reuse_minutes=30))
    await fetch(router, f"{site}/never-clears")

    assert await fetch(router, f"{site}/never-clears") == ["solver (reused)", "solver"]


async def test_expires_after_reuse_minutes(site: str, clock: Clock) -> None:
    router = Router(config(site, reuse_minutes=30))
    await fetch(router, f"{site}/needs-clearance")

    clock.now += 31 * 60
    assert await fetch(router, f"{site}/needs-clearance") == ["solver"]


async def test_post_is_not_reused(site: str, clock: Clock) -> None:
    router = Router(config(site, reuse_minutes=30))
    await fetch(router, f"{site}/needs-clearance")

    # A blocked reuse would mean sending the POST twice.
    assert await fetch(router, f"{site}/form", method="POST") == ["solver"]


@pytest.mark.parametrize(
    ("path", "method", "headers"),
    [
        # A POST's answer (a login's session cookie) belongs to that caller.
        ("/form", "POST", {}),
        # So do cookies the caller sent along.
        ("/needs-clearance", "GET", {"Cookie": "session=mine"}),
        # The browser ended on another site: the cookies are that site's.
        ("/fs-elsewhere", "GET", {}),
    ],
)
async def test_a_solve_holding_a_callers_state_is_not_kept(
    site: str, clock: Clock, path: str, method: str, headers: dict[str, str]
) -> None:
    router = Router(config(site, reuse_minutes=30))
    result = await router.fetch(
        FetchRequest.model_validate(
            {"url": site + path, "method": method, "headers": headers}
        )
    )

    assert [a.engine for a in result.attempts] == ["solver"]
    assert router.clearances.entries() == []


async def test_reused_through_the_proxy_that_solved_it(site: str, clock: Clock) -> None:
    # The fake site also answers as a forward proxy ("via proxy: <url>").
    router = Router(config(site, pool=True, reuse_minutes=30))
    await fetch(router, f"{site}/needs-clearance")

    result = await router.fetch(
        FetchRequest.model_validate({"url": f"{site}/needs-clearance"})
    )

    [attempt] = result.attempts
    assert attempt.engine == "solver (reused)"
    assert attempt.proxy == f"http://{site.removeprefix('http://')}"
    assert result.response.body.startswith(b"via proxy:")


async def test_cookie_values_are_never_logged(
    site: str, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    router = Router(config(site, reuse_minutes=30))
    with caplog.at_level(logging.DEBUG):
        await fetch(router, f"{site}/needs-clearance")
        await fetch(router, f"{site}/needs-clearance")

    logged = " ".join(
        f"{r.getMessage()} {getattr(r, 'fields', '')}" for r in caplog.records
    )
    assert "solved challenge reused" in logged
    assert "cf_clearance=token" not in logged


def test_store_needs_cookies_and_a_user_agent(clock: Clock) -> None:
    store = ClearanceStore()
    store.put("a.example", "solver", "", ["cf_clearance=x"], None, 30)
    store.put("b.example", "solver", "Mozilla/5.0", [], None, 30)

    assert store.get("a.example") is None and store.get("b.example") is None


def test_store_forgets_the_oldest_hosts_first(
    monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    monkeypatch.setattr(ClearanceStore, "MAX_HOSTS", 2)
    store = ClearanceStore()
    for host in ("a.example", "b.example", "c.example"):
        store.put(host, "solver", "Mozilla/5.0", ["cf_clearance=x; Path=/"], None, 30)

    assert store.get("a.example") is None
    stored = store.get("c.example")
    assert stored is not None and stored.cookie == "cf_clearance=x"


async def test_a_failing_reuse_is_dropped_too(site: str, clock: Clock) -> None:
    # The fake solver ignores its proxy, so the clearance is kept with a proxy nothing listens on.
    data = config(site, reuse_minutes=30).model_dump(mode="json")
    data["proxy_pools"] = {"dead": {"sources": [{"urls": ["http://127.0.0.1:9"]}]}}
    data["engines"]["solver"]["proxy_pool"] = "dead"
    router = Router(Config.model_validate(data))
    await fetch(router, f"{site}/needs-clearance")

    result = await router.fetch(
        FetchRequest.model_validate({"url": f"{site}/needs-clearance"})
    )

    reused, solved = result.attempts
    assert reused.engine == "solver (reused)" and reused.error is not None
    assert solved.engine == "solver"
