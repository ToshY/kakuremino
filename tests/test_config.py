from pathlib import Path

import pytest
from pydantic import ValidationError

from kakuremino.config import Config, load_config
from kakuremino.engines.curl_cffi_engine import CurlCffiEngineConfig

TOML = """
allow_private_targets = true

[engines.plain]
type = "curl_cffi"

[engines.browser]
type = "curl_cffi"
impersonate = "chrome"

[[routes]]
hosts = ["*.example.com"]
chain = ["browser"]

[[routes]]
hosts = ["*"]
chain = ["plain", "browser"]
"""

YAML = """
allow_private_targets: true
engines:
  plain: { type: curl_cffi }
  browser: { type: curl_cffi, impersonate: chrome }
routes:
  - hosts: ["*.example.com"]
    chain: [browser]
  - hosts: ["*"]
    chain: [plain, browser]
"""


def test_defaults() -> None:
    config = Config()
    assert config.allow_private_targets is False
    impersonated = {
        name: engine.impersonate
        for name, engine in config.engines.items()
        if isinstance(engine, CurlCffiEngineConfig)
    }
    assert impersonated == {"firefox": "firefox", "chrome": "chrome"}
    assert config.route_for("example.com") is config.routes[0]
    assert config.routes[0].chain == ["firefox", "chrome"]


@pytest.mark.parametrize("name", ["kakuremino.yaml", "kakuremino.yml"])
def test_toml_and_yaml_load_the_same(tmp_path: Path, name: str) -> None:
    (tmp_path / "kakuremino.toml").write_text(TOML)
    (tmp_path / name).write_text(YAML)
    assert load_config(tmp_path / "kakuremino.toml") == load_config(tmp_path / name)


def test_env_var_selects_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "kakuremino.toml"
    path.write_text(TOML)
    monkeypatch.setenv("KAKUREMINO_CONFIG", str(path))
    assert load_config().allow_private_targets is True


def test_routes_match_in_order() -> None:
    config = Config.model_validate(
        {
            "engines": {"a": {"type": "curl_cffi"}, "b": {"type": "curl_cffi"}},
            "routes": [
                {"hosts": ["*.example.com"], "chain": ["a"]},
                {"hosts": ["*"], "chain": ["b"]},
            ],
        }
    )
    assert config.route_for("www.EXAMPLE.com") is config.routes[0]
    assert config.route_for("example.com") is config.routes[1]
    assert config.route_for("example.com") is config.routes[1]


def test_unknown_engine_in_chain() -> None:
    with pytest.raises(ValidationError, match="unknown engine"):
        Config.model_validate({"routes": [{"hosts": ["*"], "chain": ["missing"]}]})


def test_unknown_browser() -> None:
    with pytest.raises(ValidationError, match="unknown browser"):
        Config.model_validate(
            {
                "engines": {"x": {"type": "curl_cffi", "impersonate": "netscape"}},
                "routes": [],
            }
        )


def test_unknown_key() -> None:
    with pytest.raises(ValidationError):
        Config.model_validate({"engins": {}})


def test_unknown_file_type(tmp_path: Path) -> None:
    path = tmp_path / "kakuremino.json"
    path.write_text("{}")
    with pytest.raises(ValueError, match="must be a .toml"):
        load_config(path)


def test_flaresolverr_engine_needs_url() -> None:
    with pytest.raises(ValidationError, match="url"):
        Config.model_validate(
            {"engines": {"x": {"type": "flaresolverr"}}, "routes": []}
        )


def test_engine_type_required() -> None:
    with pytest.raises(ValidationError, match="type"):
        Config.model_validate(
            {"engines": {"x": {"impersonate": "chrome"}}, "routes": []}
        )


def test_invalid_ja3() -> None:
    with pytest.raises(ValidationError, match="ja3"):
        Config.model_validate(
            {"engines": {"x": {"type": "curl_cffi", "ja3": "not-a-ja3"}}, "routes": []}
        )


def test_without_routes_every_host_tries_all_engines_in_order() -> None:
    config = Config.model_validate(
        {"engines": {"b": {"type": "curl_cffi"}, "a": {"type": "curl_cffi"}}}
    )

    assert [(r.hosts, r.chain) for r in config.routes] == [(["*"], ["b", "a"])]


def test_explicitly_empty_routes_stay_empty() -> None:
    assert Config.model_validate({"routes": []}).routes == []
