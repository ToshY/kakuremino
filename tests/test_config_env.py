import logging
from pathlib import Path

import pytest
from pydantic import ValidationError

from kakuremino.config import load_config
from kakuremino.engines.curl_cffi_engine import CurlCffiEngineConfig

ROUTES = '[{"hosts": ["*.example.com"], "chain": ["akamai"]}, {"hosts": ["*"], "chain": ["browser"]}]'


def curl(config_engine: object) -> CurlCffiEngineConfig:
    assert isinstance(config_engine, CurlCffiEngineConfig)
    return config_engine


def test_environment_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KAKUREMINO_ALLOW_PRIVATE_TARGETS", "true")
    monkeypatch.setenv("KAKUREMINO_PROXY__ENABLED", "true")
    monkeypatch.setenv("KAKUREMINO_PROXY__PORT", "9090")
    monkeypatch.setenv("KAKUREMINO_ENGINES__BROWSER__TYPE", "curl_cffi")
    monkeypatch.setenv("KAKUREMINO_ENGINES__BROWSER__IMPERSONATE", "chrome")
    monkeypatch.setenv("KAKUREMINO_ENGINES__AKAMAI__TYPE", "curl_cffi")
    monkeypatch.setenv("KAKUREMINO_ENGINES__AKAMAI__IMPERSONATE", "firefox")
    monkeypatch.setenv("KAKUREMINO_ROUTES", ROUTES)

    config = load_config()

    assert config.allow_private_targets is True
    assert (config.proxy.enabled, config.proxy.port) == (True, 9090)
    assert curl(config.engines["akamai"]).impersonate == "firefox"
    assert [r.chain for r in config.routes] == [["akamai"], ["browser"]]


def test_environment_overrides_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "kakuremino.yaml"
    path.write_text(
        "engines:\n"
        "  browser: { type: curl_cffi, impersonate: chrome, verify: true }\n"
        "routes:\n"
        "  - hosts: ['*']\n"
        "    chain: [browser]\n"
    )
    monkeypatch.setenv("KAKUREMINO_CONFIG", str(path))
    monkeypatch.setenv("KAKUREMINO_ENGINES__BROWSER__IMPERSONATE", "safari")

    browser = curl(load_config().engines["browser"])

    assert browser.impersonate == "safari"  # from the environment
    assert browser.verify is True  # the rest of the engine still from the file


def test_proxy_pool_from_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "KAKUREMINO_PROXY_POOLS__VPN__SOURCES",
        '[{"urls": ["socks5h://a:1080", "socks5h://b:1080"]}]',
    )

    config = load_config()

    assert config.proxy_pools["vpn"].urls() == ["socks5h://a:1080", "socks5h://b:1080"]


def test_env_and_file_references(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = tmp_path / "browser_proxy"
    secret.write_text("socks5h://user:pass@vpn:1080\n")
    monkeypatch.setenv("PROXY_FOR_PLAIN", "http://proxy:3128")
    monkeypatch.setenv("KAKUREMINO_ENGINES__BROWSER__TYPE", "curl_cffi")
    monkeypatch.setenv("KAKUREMINO_ENGINES__BROWSER__PROXY", f"file://{secret}")
    monkeypatch.setenv("KAKUREMINO_ENGINES__PLAIN__TYPE", "curl_cffi")
    monkeypatch.setenv("KAKUREMINO_ENGINES__PLAIN__PROXY", "env://PROXY_FOR_PLAIN")

    config = load_config()

    assert curl(config.engines["browser"]).proxy == "socks5h://user:pass@vpn:1080"
    assert curl(config.engines["plain"]).proxy == "http://proxy:3128"


def test_references_in_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "kakuremino.toml"
    path.write_text('[engines.e]\ntype = "curl_cffi"\nproxy = "env://MY_PROXY"\n')
    monkeypatch.setenv("KAKUREMINO_CONFIG", str(path))
    monkeypatch.setenv("MY_PROXY", "socks5://p:1080")
    monkeypatch.setenv("KAKUREMINO_ROUTES", "[]")

    assert curl(load_config().engines["e"]).proxy == "socks5://p:1080"


@pytest.mark.parametrize(
    "name, value, error",
    [
        (
            "KAKUREMINO_ENGINES__X__PROXY",
            "env://NOT_SET_ANYWHERE",
            "NOT_SET_ANYWHERE is not set",
        ),
        (
            "KAKUREMINO_ENGINES__X__PROXY",
            "file:///no/such/file",
            "file:///no/such/file",
        ),
        ("KAKUREMINO_ENGINS__X__TYPE", "curl_cffi", "'engins' is not a setting"),
        ("KAKUREMINO_ROUTES", "[{broken", "invalid JSON"),
        ("KAKUREMINO_ENGINES____TYPE", "curl_cffi", "empty part"),
    ],
)
def test_errors(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str, error: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=error):
        load_config()


def test_routes_by_index(monkeypatch: pytest.MonkeyPatch) -> None:
    for i in range(12):  # index 10 and 11 come after 9, not after 1
        monkeypatch.setenv(f"KAKUREMINO_ROUTES__{i}__HOSTS__0", f"h{i}.example.com")
        monkeypatch.setenv(f"KAKUREMINO_ROUTES__{i}__CHAIN__0", "chrome")
    monkeypatch.setenv("KAKUREMINO_ROUTES__11__HOSTS__1", "*")

    routes = load_config().routes

    assert [r.hosts for r in routes][9:] == [
        ["h9.example.com"],
        ["h10.example.com"],
        ["h11.example.com", "*"],
    ]
    assert {tuple(r.chain) for r in routes} == {("chrome",)}


def test_index_changes_or_adds_an_entry_of_the_files_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "kakuremino.yaml"
    path.write_text(
        "engines:\n"
        "  browser: { type: curl_cffi, impersonate: chrome }\n"
        "  akamai: { type: curl_cffi, impersonate: firefox }\n"
        "routes:\n"
        "  - { hosts: ['*.example.com'], chain: [akamai] }\n"
        "  - { hosts: ['*'], chain: [browser] }\n"
    )
    monkeypatch.setenv("KAKUREMINO_CONFIG", str(path))
    monkeypatch.setenv("KAKUREMINO_ROUTES__1__CHAIN__0", "akamai")
    monkeypatch.setenv("KAKUREMINO_ROUTES__2", '{"hosts": ["x"], "chain": ["browser"]}')

    routes = load_config().routes

    assert [(r.hosts, r.chain) for r in routes] == [
        (["*.example.com"], ["akamai"]),
        (["*"], ["akamai"]),  # only the chain changed
        (["x"], ["browser"]),  # added
    ]


def test_json_then_index(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KAKUREMINO_ENGINES__BROWSER__TYPE", "curl_cffi")
    monkeypatch.setenv("KAKUREMINO_ENGINES__AKAMAI__TYPE", "curl_cffi")
    monkeypatch.setenv("KAKUREMINO_ROUTES", ROUTES)
    monkeypatch.setenv("KAKUREMINO_ROUTES__0__CHAIN", '["browser"]')

    assert [r.chain for r in load_config().routes] == [["browser"], ["browser"]]


def test_pool_sources_by_index(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "KAKUREMINO_PROXY_POOLS__VPN__SOURCES__0__URLS__0", "socks5h://a:1080"
    )
    monkeypatch.setenv(
        "KAKUREMINO_PROXY_POOLS__VPN__SOURCES__0__URLS__1", "socks5h://b:1080"
    )

    config = load_config()

    assert config.proxy_pools["vpn"].urls() == ["socks5h://a:1080", "socks5h://b:1080"]


@pytest.mark.parametrize(
    "variables, error_type, error",
    [
        (
            {"KAKUREMINO_ROUTES__1__CHAIN__0": "browser"},
            ValueError,
            "index 1 skips entries",
        ),
        (
            {"KAKUREMINO_ROUTES": ROUTES, "KAKUREMINO_ROUTES__FIRST__CHAIN": "x"},
            ValueError,
            "'first' is not a list index",
        ),
        (
            {"KAKUREMINO_PROXY__PORT": "8080", "KAKUREMINO_PROXY__PORT__0": "1"},
            TypeError,
            "can't set '0' inside a single value",
        ),
    ],
    ids=["gap", "not-a-number", "inside-a-value"],
)
def test_index_errors(
    monkeypatch: pytest.MonkeyPatch,
    variables: dict[str, str],
    error_type: type[Exception],
    error: str,
) -> None:
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(error_type, match=error):
        load_config()


def test_unknown_key_inside_a_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KAKUREMINO_PROXY__ENABLD", "true")
    with pytest.raises(ValidationError, match="enabld"):
        load_config()


def test_other_variables_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KAKUREMINO_NORD_PASSWORD", "secret")  # a user's own variable
    monkeypatch.setenv("KAKUREMINO_API_KEYS", "k")
    monkeypatch.setenv("KAKUREMINO_LOG_FORMAT", "text")

    assert load_config().engines.keys() == {"firefox", "chrome"}  # the defaults


def test_names_are_logged_without_values(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("KAKUREMINO_ENGINES__BROWSER__TYPE", "curl_cffi")
    monkeypatch.setenv(
        "KAKUREMINO_ENGINES__BROWSER__PROXY", "socks5h://user:hunter2@vpn:1080"
    )
    with caplog.at_level(logging.INFO):
        load_config()

    assert "KAKUREMINO_ENGINES__BROWSER__PROXY" in caplog.text
    assert "hunter2" not in caplog.text


def test_limits_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KAKUREMINO_LIMITS__DNS_TIMEOUT_SECONDS", "20")
    monkeypatch.setenv("KAKUREMINO_LIMITS__REQUEST_BODY_MB", "64")
    monkeypatch.setenv("KAKUREMINO_ENGINES__BIG__TYPE", "curl_cffi")
    monkeypatch.setenv("KAKUREMINO_ENGINES__BIG__MAX_RESPONSE_MB", "512")

    config = load_config()

    assert (config.limits.dns_timeout_seconds, config.limits.request_body_mb) == (
        20,
        64,
    )
    assert config.limits.proxy_connections == 256  # the default
    assert config.engines["big"].max_response_mb == 512


@pytest.mark.parametrize(
    "name, value",
    [
        ("KAKUREMINO_LIMITS__REQUEST_BODY_MB", "0"),
        ("KAKUREMINO_LIMITS__DNS_TIMEOUT_SECONDS", "3600"),
        ("KAKUREMINO_LIMITS__PROXY_CONNECTIONS", "0"),
        ("KAKUREMINO_ENGINES__FIREFOX__MAX_RESPONSE_MB", "0"),
    ],
    ids=["body-zero", "dns-hour", "connections-zero", "response-zero"],
)
def test_limits_out_of_bounds_are_refused(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    if "ENGINES" in name:
        monkeypatch.setenv("KAKUREMINO_ENGINES__FIREFOX__TYPE", "curl_cffi")
    with pytest.raises(ValidationError):
        load_config()
