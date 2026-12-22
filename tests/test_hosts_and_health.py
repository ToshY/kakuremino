import json
import logging
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from click.testing import CliRunner
from fastapi.testclient import TestClient

from kakuremino.api import create_app
from kakuremino.cli import cli
from kakuremino.config import Config
from kakuremino.core import clearance, engine_memory
from kakuremino.core.router import Router
from kakuremino.schemas import hosts_response


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(engine_memory, "_now", clock)
    monkeypatch.setattr(clearance, "_now", clock)
    return clock


def remembering_config(site: str) -> Config:
    # curl_cffi gets the fake site's challenge on /needs-clearance; the fake solver gets through.
    return Config.model_validate(
        {
            "allow_private_targets": True,
            "engines": {
                "plain": {"type": "curl_cffi"},
                "solver": {"type": "flaresolverr", "url": site, "reuse_minutes": 30},
            },
            "routes": [
                {"hosts": ["*"], "chain": ["plain", "solver"], "remember": True}
            ],
        }
    )


def health_config(site: str, failing: bool = True) -> Config:
    engines: dict[str, Any] = {
        "plain": {"type": "curl_cffi"},
        "solver": {"type": "flaresolverr", "url": site},
    }
    if failing:
        # Like TRAWL while its browsers start: /health answers 503.
        engines["starting"] = {"type": "flaresolverr", "url": f"{site}/starting"}
        engines["down"] = {
            "type": "flaresolverr",
            "url": "http://user:secret@127.0.0.1:9",
        }
    return Config.model_validate({"engines": engines})


def test_hosts_shows_what_a_fetch_left_behind(site: str, clock: Clock) -> None:
    with TestClient(create_app(remembering_config(site))) as client:
        client.post("/api/v1/fetch", json={"url": f"{site}/needs-clearance"})
        clock.now += 60
        answer = client.get("/api/v1/hosts").json()

    assert answer == {
        "remembered": [
            {"host": "127.0.0.1", "route": 0, "engine": "solver", "seconds_left": 3540}
        ],
        "reusable": [
            {
                "host": "127.0.0.1",
                "engine": "solver",
                "proxy": None,
                "cookies": ["cf_clearance"],
                "seconds_left": 1740,
            }
        ],
    }


def test_hosts_never_shows_cookie_values_or_proxy_credentials(
    site: str, clock: Clock
) -> None:
    router = Router(remembering_config(site))
    router.clearances.put(
        "www.example.com",
        "solver",
        "Mozilla/5.0",
        ["cf_clearance=secret-value; Path=/", "__cf_bm=other-value"],
        "socks5://user:secret-password@proxy.example.net:1080",
        30,
    )

    answer = hosts_response(router)

    [reusable] = answer.reusable
    assert reusable.cookies == ["cf_clearance", "__cf_bm"]
    assert reusable.proxy == "socks5://proxy.example.net:1080"
    assert "secret" not in answer.model_dump_json()


def test_hosts_leaves_out_what_expired(site: str, clock: Clock) -> None:
    router = Router(remembering_config(site))
    router.memory.remember((0, "www.example.com"), "solver", 60)
    router.clearances.put(
        "www.example.com", "solver", "Mozilla/5.0", ["cf_clearance=x"], None, 30
    )

    clock.now += 31 * 60
    assert hosts_response(router).reusable == []
    assert len(hosts_response(router).remembered) == 1

    clock.now += 30 * 60
    assert hosts_response(router).remembered == []


def test_engines_health(site: str, caplog: pytest.LogCaptureFixture) -> None:
    with TestClient(create_app(health_config(site))) as client:
        answer = client.get("/api/v1/engines/health").json()

    by_name = {engine["name"]: engine for engine in answer["engines"]}
    assert list(by_name) == ["plain", "solver", "starting", "down"]
    assert by_name["plain"] == {
        "name": "plain",
        "healthy": None,
        "error": None,
        "elapsed_ms": None,
    }
    assert by_name["solver"]["healthy"] is True
    assert by_name["solver"]["error"] is None
    assert by_name["solver"]["elapsed_ms"] is not None
    assert by_name["starting"]["healthy"] is False
    assert by_name["starting"]["error"].endswith("/starting/health: HTTP 503")
    assert by_name["down"]["healthy"] is False
    assert by_name["down"]["error"].startswith("http://127.0.0.1:9/health: ")

    unhealthy = [r for r in caplog.records if r.getMessage() == "engine unhealthy"]
    assert len(unhealthy) == 2
    assert "secret" not in json.dumps(answer) + caplog.text


def write_config(config: Config, tmp_path: Path) -> Path:
    path = tmp_path / "kakuremino.yaml"
    path.write_text(yaml.safe_dump(config.model_dump(mode="json"), sort_keys=False))
    return path


def without_timing(answer: dict[str, Any]) -> list[dict[str, Any]]:
    # curl's errors mention how long the connection took ("after 1 ms").
    return [
        {
            **e,
            "elapsed_ms": e["elapsed_ms"] is not None,
            "error": e["error"] and re.sub(r"after \d+ ms", "after N ms", e["error"]),
        }
        for e in answer["engines"]
    ]


def test_cli_health_matches_the_api(site: str, tmp_path: Path) -> None:
    config = health_config(site)
    with TestClient(create_app(config)) as client:
        api = client.get("/api/v1/engines/health").json()

    result = CliRunner().invoke(
        cli, ["engines", "--health", "--config", str(write_config(config, tmp_path))]
    )

    assert result.exit_code == 1  # An engine failed its check.
    assert without_timing(json.loads(result.stdout)) == without_timing(api)


def test_cli_health_exits_0_when_every_check_passes(site: str, tmp_path: Path) -> None:
    config = health_config(site, failing=False)

    result = CliRunner().invoke(
        cli, ["engines", "--health", "--config", str(write_config(config, tmp_path))]
    )

    assert result.exit_code == 0


@pytest.mark.parametrize("path", ["/api/v1/hosts", "/api/v1/engines/health"])
def test_api_key_required(
    site: str, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KAKUREMINO_API_KEYS", "test-key-test-key-test-key-test-key")
    with TestClient(create_app(health_config(site))) as client:
        assert client.get(path).status_code == 401
        assert (
            client.get(
                path,
                headers={"Authorization": "Bearer test-key-test-key-test-key-test-key"},
            ).status_code
            == 200
        )


def test_health_logs_at_warning_only_for_failures(
    site: str, caplog: pytest.LogCaptureFixture
) -> None:
    config = health_config(site, failing=False)
    with caplog.at_level(logging.WARNING), TestClient(create_app(config)) as client:
        client.get("/api/v1/engines/health")

    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
