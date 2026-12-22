import asyncio
from collections.abc import Iterator
from importlib.metadata import EntryPoint
from typing import Literal

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from kakuremino.api import create_app
from kakuremino.config import Config
from kakuremino.core import router as router_module
from kakuremino.core.engine import EngineConfigBase, EngineError, EngineType
from kakuremino.core.models import EngineResponse, FetchRequest
from kakuremino.core.router import AllEnginesFailed, Router
from kakuremino.core.safety import check_target
from kakuremino.engines import registry


class EchoConfig(EngineConfigBase):
    type: Literal["echo"] = "echo"
    greeting: str = "hello"


class EchoEngine:
    def __init__(self, config: EchoConfig, allow_private_targets: bool):
        self.config = config
        self.allow_private_targets = allow_private_targets

    async def fetch(self, request: FetchRequest) -> EngineResponse:
        await check_target(str(request.url), self.allow_private_targets)
        body = f"{self.config.greeting} {request.url}".encode()
        return EngineResponse(
            str(request.url), 200, {"content-type": "text/plain"}, body
        )


ECHO = EngineType(EchoConfig, EchoEngine)


class PooledEchoConfig(EngineConfigBase):
    type: Literal["pooled_echo"] = "pooled_echo"
    proxy_pool: str | None = None  # Declaring it opts the plugin in to proxy pools.


class PooledEchoEngine:
    def __init__(self, config: PooledEchoConfig, allow_private_targets: bool):
        self.allow_private_targets = allow_private_targets

    async def fetch(
        self, request: FetchRequest, proxy: str | None = None
    ) -> EngineResponse:
        await check_target(str(request.url), self.allow_private_targets)
        if proxy is not None and "down." in proxy:
            raise EngineError("proxy unreachable", proxy_problem="unreachable")
        return EngineResponse(
            str(request.url),
            200,
            {"content-type": "text/plain"},
            f"via {proxy}".encode(),
        )


POOLED_ECHO = EngineType(PooledEchoConfig, PooledEchoEngine)


class CheckedEchoConfig(EngineConfigBase):
    type: Literal["checked_echo"] = "checked_echo"
    state: Literal["fine", "failing", "slow"] = "fine"


class CheckedEchoEngine(EchoEngine):
    def __init__(self, config: CheckedEchoConfig, allow_private_targets: bool):
        self.state = config.state
        self.allow_private_targets = allow_private_targets
        self.config = EchoConfig()

    async def health(self) -> str | None:
        if self.state == "failing":
            raise EngineError("backend refused the connection")
        if self.state == "slow":
            await asyncio.sleep(1)
        return None


CHECKED_ECHO = EngineType(CheckedEchoConfig, CheckedEchoEngine)


def install(monkeypatch: pytest.MonkeyPatch, *plugins: tuple[str, str]) -> None:
    """Pretend packages declaring these `kakuremino.engines` entry points are installed."""
    points = [
        EntryPoint(name, value, registry.ENTRY_POINT_GROUP) for name, value in plugins
    ]
    monkeypatch.setattr(registry, "entry_points", lambda group: points)
    registry.engine_types.cache_clear()


@pytest.fixture(autouse=True)
def fresh_registry() -> Iterator[None]:
    registry.engine_types.cache_clear()
    yield
    registry.engine_types.cache_clear()


def test_plugin_engine_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, ("echo", "tests.test_plugins:ECHO"))
    config = Config.model_validate(
        {
            "allow_private_targets": True,  # no real DNS lookup of example.com
            "engines": {"echo": {"type": "echo", "greeting": "hi"}},
            "routes": [{"hosts": ["*"], "chain": ["echo"]}],
        }
    )
    with TestClient(create_app(config)) as client:
        data = client.post("/api/v1/fetch", json={"url": "https://example.com/"}).json()
        engines = client.get("/api/v1/engines").json()

    assert data["body"] == "hi https://example.com/"
    assert data["engine"] == "echo"
    assert engines["engines"] == [
        {
            "name": "echo",
            "type": "echo",
            # Every engine gets the router's retry settings and max_concurrent.
            "settings": {
                "max_response_mb": 64,
                "retries": 0,
                "retry_on": ["error", "rate_limited"],
                "backoff": 1.0,
                "max_concurrent": None,
                "greeting": "hi",
            },
        }
    ]


def test_plugin_settings_are_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, ("echo", "tests.test_plugins:ECHO"))
    with pytest.raises(ValidationError, match="greetings"):
        Config.model_validate(
            {"engines": {"x": {"type": "echo", "greetings": "typo"}}, "routes": []}
        )


def test_unknown_type_lists_known_types(monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, ("echo", "tests.test_plugins:ECHO"))
    with pytest.raises(
        ValidationError, match=r"unknown type 'camoufox'.*'curl_cffi', 'echo'"
    ):
        Config.model_validate({"engines": {"x": {"type": "camoufox"}}, "routes": []})


def test_plugin_cannot_replace_a_builtin(monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, ("curl_cffi", "tests.test_plugins:ECHO"))
    with pytest.raises(RuntimeError, match="already taken"):
        registry.engine_types()


def test_broken_plugin(monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, ("broken", "tests.no_such_module:ENGINE"))
    with pytest.raises(RuntimeError, match="cannot load engine plugin 'broken'"):
        registry.engine_types()


def test_plugin_must_be_an_engine_type(monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, ("odd", "tests.test_plugins:EchoEngine"))
    with pytest.raises(TypeError, match="must be an EngineType"):
        registry.engine_types()


def pooled_config(proxies: list[str]) -> Config:
    return Config.model_validate(
        {
            "allow_private_targets": True,
            "proxy_pools": {"vpn": {"sources": [{"urls": proxies}]}},
            "engines": {"echo": {"type": "pooled_echo", "proxy_pool": "vpn"}},
            "routes": [{"hosts": ["*"], "chain": ["echo"]}],
        }
    )


@pytest.mark.anyio
async def test_plugin_gets_a_proxy_from_its_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install(monkeypatch, ("pooled_echo", "tests.test_plugins:POOLED_ECHO"))
    router = Router(pooled_config(["http://up.example:8080"]))

    result = await router.fetch(
        FetchRequest.model_validate({"url": "https://a.example/"})
    )

    assert result.response.body == b"via http://up.example:8080"
    assert result.attempts[0].proxy == "http://up.example:8080"


@pytest.mark.anyio
async def test_plugin_proxy_problem_benches_the_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install(monkeypatch, ("pooled_echo", "tests.test_plugins:POOLED_ECHO"))
    router = Router(pooled_config(["http://down.example:8080"]))

    with pytest.raises(AllEnginesFailed):
        await router.fetch(FetchRequest.model_validate({"url": "https://a.example/"}))

    [state] = router.pools["vpn"].status()["proxies"]
    assert state["state"] == "benched"


def test_plugin_without_the_field_cannot_use_a_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install(monkeypatch, ("echo", "tests.test_plugins:ECHO"))
    with pytest.raises(ValidationError, match="proxy_pool"):
        Config.model_validate(
            {
                "proxy_pools": {
                    "vpn": {"sources": [{"urls": ["http://up.example:1"]}]}
                },
                "engines": {"echo": {"type": "echo", "proxy_pool": "vpn"}},
            }
        )


@pytest.mark.anyio
async def test_plugin_health_check_is_optional(monkeypatch: pytest.MonkeyPatch) -> None:
    install(
        monkeypatch,
        ("echo", "tests.test_plugins:ECHO"),
        ("checked_echo", "tests.test_plugins:CHECKED_ECHO"),
    )
    monkeypatch.setattr(router_module, "HEALTH_TIMEOUT", 0.05)
    router = Router(
        Config.model_validate(
            {
                "engines": {
                    "unchecked": {"type": "echo"},
                    "fine": {"type": "checked_echo"},
                    "failing": {"type": "checked_echo", "state": "failing"},
                    "slow": {"type": "checked_echo", "state": "slow"},
                }
            }
        )
    )

    checks = {c.engine: (c.healthy, c.error) for c in await router.check_health()}

    assert checks == {
        "unchecked": (None, None),
        "fine": (True, None),
        "failing": (False, "backend refused the connection"),
        "slow": (False, "no answer within 0.05 s"),
    }
