import socket
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from kakuremino.api import create_app
from kakuremino.config import Config
from kakuremino.core import proxy_pool as pool_module
from kakuremino.core import router as router_module
from kakuremino.core.engine import EngineError
from kakuremino.core.models import FetchRequest
from kakuremino.core.proxy_pool import Proxy, ProxyPool
from kakuremino.core.router import AllEnginesFailed, Router
from kakuremino.engines.curl_cffi_engine import CurlCffiEngine, CurlCffiEngineConfig
from tests.conftest import Socks5Server

pytestmark = pytest.mark.anyio

A, B, C = Proxy("socks5://a:1080"), Proxy("socks5://b:1080"), Proxy("socks5://c:1080")


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(pool_module, "_now", clock)
    return clock


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    async def skip(seconds: float) -> None:
        pass

    monkeypatch.setattr(router_module, "_sleep", skip)


def closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


# --- rotation -------------------------------------------------------------------------------


def test_round_robin() -> None:
    pool = ProxyPool("p", [A, B, C], rotation="round_robin")

    assert [pool.candidates("x")[0] for _ in range(4)] == [A, B, C, A]
    assert pool.candidates("x") == [B, C, A]


def test_sticky_keeps_a_host_on_its_proxy(clock: Clock) -> None:
    pool = ProxyPool("p", [A, B, C], rotation="sticky", sticky_minutes=30)
    pool.report_success(B, "shop.example")

    assert all(pool.candidates("shop.example")[0] == B for _ in range(10))
    assert pool.status()["sticky_hosts"] == 1

    clock.now += 29 * 60
    assert pool.candidates("shop.example")[0] == B
    pool.report_success(B, "shop.example")  # used again: the 30 minutes start over
    clock.now += 29 * 60
    assert pool.candidates("shop.example")[0] == B

    clock.now += 31 * 60
    assert pool.status()["sticky_hosts"] == 0


def test_sticky_moves_on_when_its_proxy_is_benched(clock: Clock) -> None:
    pool = ProxyPool("p", [A, B], rotation="sticky")
    pool.report_success(A, "shop.example")
    pool.report_failure(A, "unreachable", "down")

    assert pool.candidates("shop.example") == [B]
    pool.report_success(B, "shop.example")
    clock.now += 10 * 60  # A's bench is over, but the host now sticks to B
    assert pool.candidates("shop.example")[0] == B


# --- benching -------------------------------------------------------------------------------


def test_bench_doubles_and_resets(clock: Clock) -> None:
    pool = ProxyPool("p", [A, B])

    pool.report_failure(A, "unreachable", "down")
    assert pool.candidates("x") == [B]
    clock.now += 5 * 60
    assert set(pool.candidates("x")) == {A, B}  # 5 minutes

    pool.report_failure(A, "unreachable", "down again")
    clock.now += 9 * 60
    assert pool.candidates("x") == [B]  # now 10 minutes
    clock.now += 60
    assert set(pool.candidates("x")) == {A, B}

    pool.report_success(A, "x")
    pool.report_failure(A, "unreachable", "down")
    clock.now += 5 * 60
    assert set(pool.candidates("x")) == {A, B}  # back to 5 minutes


def test_bench_is_capped_at_six_hours(clock: Clock) -> None:
    pool = ProxyPool("p", [A, B])
    for _ in range(10):
        pool.report_failure(A, "unreachable", "down")

    status = pool.status()["proxies"]
    assert isinstance(status, list)
    assert status[0]["benched_seconds"] == 6 * 3600


def test_refusal_with_pool_scope_benches_the_pool(clock: Clock) -> None:
    pool = ProxyPool("p", [A, B, C], refusal_scope="pool")
    pool.report_failure(B, "refused", "rejected by the SOCKS5 server")

    assert len(pool.candidates("x")) == 1  # everything benched: still try one
    assert pool.status()["pool_benched_seconds"] == 15 * 60
    clock.now += 15 * 60
    assert len(pool.candidates("x")) == 3


def test_all_benched_tries_the_one_back_soonest(clock: Clock) -> None:
    pool = ProxyPool("p", [A, B])
    pool.report_failure(A, "unreachable", "down")
    pool.report_failure(A, "unreachable", "down")  # A: 10 minutes
    pool.report_failure(B, "unreachable", "down")  # B: 5 minutes

    assert pool.candidates("x") == [B]


# --- classifying engine errors --------------------------------------------------------------


async def failure(proxy: str, url: str) -> EngineError:
    engine = CurlCffiEngine(CurlCffiEngineConfig(), allow_private_targets=True)
    with pytest.raises(EngineError) as error:
        await engine.fetch(
            FetchRequest.model_validate({"url": url, "timeout": 5}), proxy=proxy
        )
    return error.value


async def test_proxy_problems_are_classified(
    site: str, socks5: Socks5Server, socks5_auth: Socks5Server
) -> None:
    closed = f"socks5h://127.0.0.1:{closed_port()}"
    unknown = "socks5h://no-such-proxy.invalid:1080"
    wrong_login = f"socks5h://user:wrong@127.0.0.1:{socks5_auth.port}"
    target_down = f"http://127.0.0.1:{closed_port()}/"

    assert (await failure(closed, f"{site}/ok")).proxy_problem == "unreachable"
    assert (await failure(unknown, f"{site}/ok")).proxy_problem == "unreachable"
    assert (await failure(wrong_login, f"{site}/ok")).proxy_problem == "refused"
    # The target refusing, behind a working proxy, isn't the proxy's fault.
    assert (
        await failure(f"socks5h://127.0.0.1:{socks5.port}", target_down)
    ).proxy_problem is None


# --- through the router and the API -----------------------------------------------------------


@pytest.fixture
def refusing_and_live(
    socks5_auth: Socks5Server, socks5: Socks5Server
) -> Iterator[tuple[str, str]]:
    yield (
        f"socks5h://user:wrong@127.0.0.1:{socks5_auth.port}",
        f"socks5h://127.0.0.1:{socks5.port}",
    )


def config(urls: list[str], **pool: object) -> Config:
    return Config.model_validate(
        {
            "allow_private_targets": True,
            "proxy_pools": {
                "vpn": {"sources": [{"urls": urls}], "rotation": "round_robin", **pool}
            },
            "engines": {
                "main": {"type": "curl_cffi", "proxy_pool": "vpn", "retries": 1}
            },
            "routes": [{"hosts": ["*"], "chain": ["main"]}],
        }
    )


async def test_a_refusing_proxy_is_benched_and_skipped(
    site: str, refusing_and_live: tuple[str, str]
) -> None:
    refusing, live = refusing_and_live
    router = Router(config([refusing, live]))

    first = await router.fetch(FetchRequest.model_validate({"url": f"{site}/ok"}))
    second = await router.fetch(FetchRequest.model_validate({"url": f"{site}/ok"}))

    refusing_label = refusing.replace("user:wrong@", "")
    assert [(a.proxy, a.status) for a in first.attempts] == [
        (refusing_label, None),
        (live, 200),
    ]
    assert [a.proxy for a in second.attempts] == [live]  # the benched proxy is skipped


async def test_a_blocked_response_does_not_bench(
    site: str, socks5: Socks5Server
) -> None:
    router = Router(config([f"socks5h://127.0.0.1:{socks5.port}"]))
    await router.fetch(FetchRequest.model_validate({"url": f"{site}/protected"}))

    proxies = router.pools["vpn"].status()["proxies"]
    assert isinstance(proxies, list)
    assert proxies[0]["state"] == "ok"


def test_proxies_endpoint(
    site: str, refusing_and_live: tuple[str, str], clock: Clock
) -> None:
    refusing, live = refusing_and_live
    with TestClient(create_app(config([refusing, live]))) as client:
        client.post("/api/v1/fetch", json={"url": f"{site}/ok"})
        data = client.get("/api/v1/proxies").json()

    pool = data["pools"]["vpn"]
    assert (pool["rotation"], pool["refusal_scope"]) == ("round_robin", "proxy")
    benched, ok = pool["proxies"]
    assert benched["state"] == "benched"
    assert benched["benched_seconds"] == 300
    assert benched["failures"] == 1
    assert "rejected by the SOCKS5 server" in benched["last_error"]
    assert (ok["proxy"], ok["state"], ok["failures"]) == (live, "ok", 0)
    assert "wrong" not in str(data)


def test_proxies_endpoint_requires_api_key(
    refusing_and_live: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KAKUREMINO_API_KEYS", "test-key-test-key-test-key-test-key")
    with TestClient(create_app(config(list(refusing_and_live)))) as client:
        assert client.get("/api/v1/proxies").status_code == 401
        headers = {"Authorization": "Bearer test-key-test-key-test-key-test-key"}
        assert client.get("/api/v1/proxies", headers=headers).status_code == 200


async def test_retries_skip_a_proxy_benched_meanwhile(
    site: str, socks5_auth: Socks5Server
) -> None:
    # One proxy, refusing the login: benched after the first try, so no retry sends the
    # same refused login again.
    refusing = f"socks5h://user:wrong@127.0.0.1:{socks5_auth.port}"
    router = Router(config([refusing]))

    with pytest.raises(AllEnginesFailed):
        await router.fetch(FetchRequest.model_validate({"url": f"{site}/ok"}))
    with pytest.raises(AllEnginesFailed) as error:
        await router.fetch(FetchRequest.model_validate({"url": f"{site}/ok"}))

    assert len(error.value.attempts) == 1  # all benched: one try, no retries
