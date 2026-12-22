"""A password never shows: not in config errors, logs, API answers or engine errors."""

import logging
from typing import Any

import pytest
from pydantic import ValidationError

from kakuremino.config import Config, Route
from kakuremino.core.models import FetchRequest
from kakuremino.core.router import AllEnginesFailed, Router
from kakuremino.engines.curl_cffi_engine import CurlCffiEngineConfig
from kakuremino.schemas import redact
from tests.conftest import Socks5Server

SECRET = "hunter2"


@pytest.mark.parametrize(
    "settings",
    [
        pytest.param(
            {"proxy_pools": {"p": {"sources": [{"urls": [f"ftp://u:{SECRET}@x:1"]}]}}},
            id="pool-url-scheme",
        ),
        pytest.param(
            {
                "proxy_pools": {
                    "p": {
                        "username": "u",
                        "password": [SECRET],
                        "sources": [{"urls": ["socks5://x:1"]}],
                    }
                }
            },
            id="pool-password-type",
        ),
        pytest.param(
            {"engines": {"e": {"type": "curl_cffi", "proxy": f"ftp://u:{SECRET}@x:1"}}},
            id="engine-proxy-scheme",
        ),
        pytest.param(
            {
                "engines": {
                    "e": {
                        "type": "curl_cffi",
                        "proxy": f"socks5://u:{SECRET}@x:1",
                        "retries": "many",
                    }
                }
            },
            id="other-error-next-to-a-proxy",
        ),
    ],
)
def test_config_errors_hide_values(settings: dict[str, Any]) -> None:
    with pytest.raises(ValidationError) as error:
        Config.model_validate(settings)

    assert SECRET not in str(error.value)


def test_engine_settings_are_redacted_at_any_depth() -> None:
    settings = {
        "proxy": f"http://user:{SECRET}@proxy:3128",
        "api_key": SECRET,
        "nested": {"token": SECRET, "mirrors": [f"socks5://u:{SECRET}@m:1080"]},
        "tokens": [SECRET, SECRET],
        "greeting": "hello",
        "impersonate": "chrome",
    }

    redacted = redact(settings)

    assert SECRET not in str(redacted)
    assert redacted["proxy"] == "http://user:***@proxy:3128"
    assert redacted["nested"]["token"] == "***"
    assert redacted["tokens"] == ["***", "***"]
    assert (redacted["greeting"], redacted["impersonate"]) == ("hello", "chrome")


@pytest.mark.parametrize(
    ("setting", "shown"),
    [
        # A token as the user name, with or without an empty password.
        (f"http://{SECRET}@proxy.example:8080", "http://***@proxy.example:8080"),
        (f"http://{SECRET}:@proxy.example:8080", "http://***@proxy.example:8080"),
        # Secret-looking query parameters; the others stay.
        (
            f"http://solver.example:8191/?token={SECRET}&region=eu",
            "http://solver.example:8191/?token=***&region=eu",
        ),
        (f"http://api.example/?api-key={SECRET}", "http://api.example/?api-key=***"),
        (
            f"http://solver.example:8191/?debug=&token={SECRET}",
            "http://solver.example:8191/?debug=&token=***",
        ),
        # An unencoded "@" or ":" in the password.
        (
            "http://user:hun@ter2@proxy.example:8080",
            "http://user:***@proxy.example:8080",
        ),
        (
            "http://user:hun:ter2@proxy.example:8080",
            "http://user:***@proxy.example:8080",
        ),
        # Not parseable, so nothing of it shows.
        (f"http://user:{SECRET}@[::1", "***"),
        ("http://solver.example:8191", "http://solver.example:8191"),
    ],
)
def test_secrets_in_urls_are_redacted(setting: str, shown: str) -> None:
    assert redact({"url": setting}) == {"url": shown}


def test_secret_headers_are_redacted() -> None:
    headers = {
        "Authorization": f"Bearer {SECRET}",
        "Cookie": f"sid={SECRET}",
        "X-Api-Key": SECRET,
        "Accept": "text/html",
    }

    assert redact({"headers": headers})["headers"] == {
        "Authorization": "***",
        "Cookie": "***",
        "X-Api-Key": "***",
        "Accept": "text/html",
    }


def test_a_proxy_port_out_of_range_is_refused() -> None:
    with pytest.raises(ValidationError, match="from 1 to 65535") as error:
        CurlCffiEngineConfig(proxy=f"http://user:{SECRET}@proxy.example:99999")
    assert SECRET not in str(error.value)


@pytest.mark.anyio
async def test_refused_proxy_login_logs_no_password(
    site: str, socks5_auth: Socks5Server, caplog: pytest.LogCaptureFixture
) -> None:
    config = Config(
        allow_private_targets=True,
        engines={
            "e": CurlCffiEngineConfig(
                proxy=f"socks5h://user:{SECRET}@127.0.0.1:{socks5_auth.port}"
            )
        },
        routes=[Route(hosts=["*"], chain=["e"])],
    )
    with caplog.at_level(logging.DEBUG), pytest.raises(AllEnginesFailed) as error:
        await Router(config).fetch(FetchRequest.model_validate({"url": f"{site}/ok"}))

    assert SECRET not in str(error.value)
    assert SECRET not in caplog.text


def test_pool_password_is_hidden_but_reaches_the_proxies() -> None:
    config = Config.model_validate(
        {
            "proxy_pools": {
                "vpn": {
                    "username": "user",
                    "password": SECRET,
                    "sources": [{"urls": ["socks5h://proxy.example:1080"]}],
                }
            }
        }
    )

    for shown in (repr(config), str(config), config.model_dump_json()):
        assert SECRET not in shown
    proxies = Router(config).pools["vpn"].current()
    assert [p.url for p in proxies] == [f"socks5h://user:{SECRET}@proxy.example:1080"]
