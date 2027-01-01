"""Regression tests for the issues found by the Python best-practices review (2026-12-12)."""

import asyncio
import base64
import logging
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from kakuremino import forward_proxy
from kakuremino.api import create_app
from kakuremino.cli import cli
from kakuremino.config import Config, ProxyConfig, Route
from kakuremino.core import router as router_module
from kakuremino.core.models import FetchRequest
from kakuremino.core.router import AllEnginesFailed, Router
from kakuremino.engines.curl_cffi_engine import CurlCffiEngineConfig
from kakuremino.log import safe_url

pytestmark = pytest.mark.anyio


# --- 1. API keys with non-ASCII characters ----------------------------------------------------


def test_non_ascii_bearer_key_is_refused_not_a_crash(
    config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KAKUREMINO_API_KEYS", "test-key-test-key-test-key-test-key")
    with TestClient(create_app(config)) as client:
        response = client.get(
            "/api/v1/engines",
            headers={b"Authorization": "Bearer s\xe9cret".encode("latin-1")},
        )

    assert response.status_code == 401


def test_non_ascii_key_in_flaresolverr_path(
    config: Config, site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KAKUREMINO_API_KEYS", "test-key-test-key-test-key-test-key")
    with TestClient(create_app(config)) as client:
        response = client.post(
            "/flaresolverr/%C3%A9/v1", json={"cmd": "request.get", "url": f"{site}/ok"}
        )

    assert response.status_code == 401


def proxy_app(**proxy: object) -> Config:
    return Config(
        allow_private_targets=True,
        proxy=ProxyConfig(enabled=True, host="127.0.0.1", port=0, **proxy),  # type: ignore[arg-type]
        engines={"plain": CurlCffiEngineConfig()},
        routes=[Route(hosts=["*"], chain=["plain"])],
    )


def open_via_proxy(
    client: TestClient, url: str, headers: dict[str, str] | None = None
) -> int:
    port = client.app.state.proxy.port  # type: ignore[attr-defined]
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": f"http://127.0.0.1:{port}"})
    )
    try:
        with opener.open(
            urllib.request.Request(url, headers=headers or {}), timeout=10
        ) as r:
            return int(r.status)
    except urllib.error.HTTPError as e:
        with e:
            return e.code


def test_non_ascii_proxy_password_is_refused_not_a_crash(
    site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KAKUREMINO_API_KEYS", "test-key-test-key-test-key-test-key")
    credentials = base64.b64encode("user:s\xe9cret".encode()).decode()
    with TestClient(create_app(proxy_app())) as client:
        status = open_via_proxy(
            client, f"{site}/ok", {"Proxy-Authorization": f"Basic {credentials}"}
        )

    assert status == 407


# --- 2. the retry number in the API -----------------------------------------------------------


def test_attempts_include_the_retry_number(config: Config, site: str) -> None:
    with TestClient(create_app(config)) as client:
        data = client.post("/api/v1/fetch", json={"url": f"{site}/protected"}).json()

    assert [(a["engine"], a["retry"]) for a in data["attempts"]] == [
        ("plain", 0),
        ("browser", 0),
    ]


# --- 4. a refresh loop survives an unexpected error -------------------------------------------


async def test_refresh_loop_survives_an_unexpected_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[int] = []

    class FlakySource:
        def __init__(self) -> None:
            self.proxies: list[object] = []
            self.refresh_minutes = 60

        def refresh(self) -> None:
            calls.append(len(calls))
            if len(calls) == 1:
                raise RuntimeError("boom")

    waits = 0

    async def sleep(seconds: float) -> None:
        nonlocal waits
        waits += 1
        if waits > 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(router_module, "_sleep", sleep)
    with caplog.at_level(logging.ERROR), pytest.raises(asyncio.CancelledError):
        await router_module._refresh_forever(FlakySource())  # type: ignore[arg-type]

    assert calls == [0, 1]  # the second refresh still ran
    assert "proxy source refresh failed" in caplog.text


# --- 5. slow clients can't hold the forward proxy ---------------------------------------------


def test_dripping_request_head_is_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(forward_proxy, "READ_TIMEOUT", 1)
    monkeypatch.setattr(forward_proxy, "FIRST_HEAD_TIMEOUT", 1)
    with TestClient(create_app(proxy_app())) as client:
        port = client.app.state.proxy.port  # type: ignore[attr-defined]
        started = time.monotonic()
        with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
            closed = False
            for byte in b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n":
                try:
                    sock.sendall(bytes([byte]))
                    time.sleep(0.2)
                except OSError:
                    closed = True
                    break
            if not closed:
                sock.settimeout(5)
                closed = sock.recv(1) == b""
        elapsed = time.monotonic() - started

    assert closed
    assert elapsed < 10  # dripping a byte every 0.2 s didn't keep it open


# --- 6. refused targets don't reveal their address ------------------------------------------


def test_refused_target_does_not_reveal_the_address(site: str) -> None:
    host_url = site.replace("127.0.0.1", "localhost")
    with TestClient(create_app(Config())) as client:
        detail = client.post("/api/v1/fetch", json={"url": f"{host_url}/ok"}).json()[
            "detail"
        ]

    assert "non-public address" in detail
    assert "127.0.0.1" not in detail
    assert "::1" not in detail


# --- 8. malformed solver replies fall through to the next engine ----------------------------


async def test_malformed_solver_reply_is_an_engine_failure(site: str) -> None:
    config = Config.model_validate(
        {
            "allow_private_targets": True,
            "engines": {"solver": {"type": "flaresolverr", "url": site}},
            "routes": [{"hosts": ["*"], "chain": ["solver"]}],
        }
    )
    with pytest.raises(AllEnginesFailed, match="unexpected reply"):
        await Router(config).fetch(
            FetchRequest.model_validate({"url": "https://example.com/fs-malformed"})
        )


# --- 9. no credentials in logs ------------------------------------------------------------------


def test_safe_url() -> None:
    assert safe_url("http://user:pw@host:8080/p?q=1") == "http://host:8080/p?q=1"
    assert safe_url("https://host/p") == "https://host/p"
    assert safe_url("http://user@host/") == "http://host/"


async def test_fetch_log_has_no_credentials(
    config: Config, site: str, caplog: pytest.LogCaptureFixture
) -> None:
    url = site.replace("http://", "http://user:hunter2@") + "/ok"
    with caplog.at_level(logging.INFO):
        await Router(config).fetch(FetchRequest.model_validate({"url": url}))

    assert "fetched" in caplog.text
    assert "hunter2" not in caplog.text


# --- 10. unexpected errors in the forward proxy -----------------------------------------------


def test_forward_proxy_answers_502_on_unexpected_errors(
    site: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(Router, "fetch", broken)
    with caplog.at_level(logging.ERROR), TestClient(create_app(proxy_app())) as client:
        status = open_via_proxy(client, f"{site}/ok")

    assert status == 502
    assert "proxy request failed" in caplog.text


# --- 12. config errors in the CLI ---------------------------------------------------------------


def test_cli_config_error_is_a_clean_message(tmp_path: Path) -> None:
    path = tmp_path / "kakuremino.json"
    path.write_text("{}")

    result = CliRunner().invoke(
        cli, ["fetch", "http://example.com/", "--config", str(path)]
    )

    assert result.exit_code == 2
    assert "must be a .toml" in result.stderr
    assert "Traceback" not in result.stderr
