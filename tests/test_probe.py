import json
import socket
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml
from click.testing import CliRunner
from fastapi.testclient import TestClient

from kakuremino.api import create_app
from kakuremino.cli import cli
from kakuremino.config import Config
from kakuremino.core import safety
from kakuremino.probe import _hosts

# The extra `firefox_go` sets a JA3 on an impersonation; the engine silences curl_cffi's warning
# about that, but pytest's own warning filters replace the engine's during a test.
pytestmark = pytest.mark.filterwarnings("ignore:JA3 fingerprint was altered")

# The fake site's /protected lets only Chrome's User-Agent through.
CONFIG: dict[str, Any] = {
    "allow_private_targets": True,
    "engines": {
        "plain": {"type": "curl_cffi"},
        "chrome": {"type": "curl_cffi", "impersonate": "chrome"},
    },
    "routes": [{"hosts": ["*"], "chain": ["plain", "chrome"]}],
}


def with_solver(site: str) -> dict[str, Any]:
    engines = {**CONFIG["engines"], "solver": {"type": "flaresolverr", "url": site}}
    return {**CONFIG, "engines": engines}


def probe(config: dict[str, Any], url: str, **options: Any) -> dict[str, Any]:
    client = TestClient(create_app(Config.model_validate(config)))
    response = client.post("/api/v1/probe", json={"url": url, **options})
    assert response.status_code == 200, response.text
    answer: dict[str, Any] = response.json()
    return answer


def through(answer: dict[str, Any]) -> dict[str, bool]:
    return {r["engine"]: r["through"] for r in answer["results"]}


def merged(config: dict[str, Any], suggestion: dict[str, Any]) -> Config:
    """The suggestion pasted into the config: its engines added, its route in front."""
    return Config.model_validate(
        {
            **config,
            "engines": {**config["engines"], **suggestion.get("engines", {})},
            "routes": suggestion["routes"] + config["routes"],
        }
    )


def test_probe_tries_each_engine_and_the_extras(site: str) -> None:
    answer = probe(CONFIG, f"{site}/protected")

    assert through(answer) == {
        "plain": False,
        "chrome": True,
        "safari": False,
        "mobile": True,  # Chrome on Android
        "firefox_go": False,
    }
    assert [r["configured"] for r in answer["results"]] == [
        True,
        True,
        False,
        False,
        False,
    ]
    plain = answer["results"][0]
    assert plain["status"] == 403
    assert plain["blocked"] == "header cf-mitigated: challenge"
    chrome = answer["results"][1]
    assert chrome["size"] == len("<html>real page</html>")
    assert chrome["title"] is None
    assert answer["through"] is True
    assert answer["route"] == {
        "hosts": ["*"],
        "chain": ["plain", "chrome"],
        "first_engine_through": False,
    }


def test_suggestion_is_a_route_to_paste_into_the_config(site: str) -> None:
    answer = probe(CONFIG, f"{site}/protected")

    assert sorted(answer["suggested_chain"]) == ["chrome", "mobile"]
    suggestion = tomllib.loads(answer["suggestion"])
    # Only the extra that the chain needs is defined.
    assert suggestion["engines"] == {
        "mobile": {"type": "curl_cffi", "impersonate": "chrome_android"}
    }
    assert suggestion["routes"] == [
        {"hosts": ["127.0.0.1"], "chain": answer["suggested_chain"]}
    ]
    config = merged(CONFIG, suggestion)
    assert config.route_for("127.0.0.1").chain == answer["suggested_chain"]  # type: ignore[union-attr]


def test_suggestion_in_yaml(site: str) -> None:
    answer = probe(CONFIG, f"{site}/protected", format="yaml")

    suggestion = yaml.safe_load(answer["suggestion"])
    assert suggestion["engines"]["mobile"]["impersonate"] == "chrome_android"
    merged(CONFIG, suggestion)


def test_extras_already_in_the_config_are_not_tried_again(site: str) -> None:
    config = {
        **CONFIG,
        "engines": {
            **CONFIG["engines"],
            "apple": {"type": "curl_cffi", "impersonate": "safari"},  # same fingerprint
            "mobile": {"type": "curl_cffi", "impersonate": "safari_ios"},  # same name
        },
    }

    answer = probe(config, f"{site}/ok")

    assert [r["engine"] for r in answer["results"]] == [
        "plain",
        "chrome",
        "apple",
        "mobile",
        "firefox_go",
    ]
    assert answer["results"][-1]["configured"] is False


def test_configured_only_skips_the_extras(site: str) -> None:
    answer = probe(CONFIG, f"{site}/protected", configured_only=True)

    assert through(answer) == {"plain": False, "chrome": True}
    assert answer["suggested_chain"] == ["chrome"]
    assert "engines" not in tomllib.loads(answer["suggestion"])


def test_nothing_got_through(site: str) -> None:
    answer = probe(CONFIG, f"{site}/never-clears")

    assert answer["through"] is False
    assert answer["suggested_chain"] == []
    assert answer["suggestion"] is None
    assert not any(through(answer).values())


def test_browser_engines_only_when_nothing_else_got_through(site: str) -> None:
    answer = probe(with_solver(site), f"{site}/protected")

    assert "solver" not in through(answer)
    assert answer["not_tried"] == ["solver"]


def test_all_tries_browser_engines_anyway(site: str) -> None:
    answer = probe(with_solver(site), f"{site}/protected", all=True)

    assert through(answer)["solver"] is True
    assert answer["not_tried"] == []
    # The two fastest others, then the browser engine.
    assert answer["suggested_chain"][-1] == "solver"
    assert len(answer["suggested_chain"]) == 3


def test_a_browser_engine_alone(site: str) -> None:
    # The fake solver "solves" every page; nothing else gets through /never-clears.
    answer = probe(with_solver(site), f"{site}/never-clears", configured_only=True)

    assert through(answer) == {"plain": False, "chrome": False, "solver": True}
    assert answer["suggested_chain"] == ["solver"]
    assert answer["results"][-1]["title"] is None
    assert answer["results"][-1]["size"] > 0


def test_title_of_a_page_that_got_through(site: str) -> None:
    # Shown so a block page the detection doesn't know stands out.
    answer = probe(CONFIG, f"{site}/titled", configured_only=True)

    assert answer["results"][0]["title"] == "Macaroni & cheese | Recipes"
    assert answer["route"]["first_engine_through"] is True


def test_probe_refuses_private_targets(site: str) -> None:
    client = TestClient(
        create_app(Config.model_validate({**CONFIG, "allow_private_targets": False}))
    )

    response = client.post("/api/v1/probe", json={"url": f"{site}/ok"})

    assert response.status_code == 403
    assert "non-public address" in response.json()["detail"]


def test_probe_of_an_unresolvable_host(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_such_host(host: str, port: int) -> list[tuple[object, ...]]:
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    monkeypatch.setattr(safety, "_resolve", no_such_host)
    # Private targets allowed skips the guard's DNS lookup.
    config = {**CONFIG, "allow_private_targets": False}
    client = TestClient(create_app(Config.model_validate(config)))

    response = client.post("/api/v1/probe", json={"url": "https://nowhere.example/"})

    assert response.status_code == 502
    assert "cannot resolve nowhere.example" in response.json()["detail"]


def test_probe_without_a_matching_route(site: str) -> None:
    config = {**CONFIG, "routes": [{"hosts": ["example.com"], "chain": ["plain"]}]}

    answer = probe(config, f"{site}/ok", configured_only=True)

    assert answer["route"] is None
    assert answer["suggested_chain"] == ["plain", "chrome"] or answer[
        "suggested_chain"
    ] == ["chrome", "plain"]


def test_probe_needs_the_api_key(site: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KAKUREMINO_API_KEYS", "test-key-test-key-test-key-test-key")
    client = TestClient(create_app(Config.model_validate(CONFIG)))

    assert client.post("/api/v1/probe", json={"url": f"{site}/ok"}).status_code == 401
    response = client.post(
        "/api/v1/probe",
        json={"url": f"{site}/ok", "configured_only": True},
        headers={"Authorization": "Bearer test-key-test-key-test-key-test-key"},
    )
    assert response.status_code == 200


@pytest.mark.parametrize(
    ("host", "patterns"),
    [
        ("www.example.com", ["example.com", "*.example.com"]),
        ("example.com", ["example.com", "*.example.com"]),
        ("recipes.example.com", ["recipes.example.com"]),
        ("127.0.0.1", ["127.0.0.1"]),
        ("::1", ["::1"]),
    ],
)
def test_route_hosts(host: str, patterns: list[str]) -> None:
    assert _hosts(host) == patterns


# The CLI


def write_config(tmp_path: Path, config: dict[str, Any], suffix: str = ".yaml") -> Path:
    path = tmp_path / f"kakuremino{suffix}"
    path.write_text(json.dumps(config))  # JSON is YAML
    return path


def without_timings(answer: dict[str, Any]) -> dict[str, Any]:
    for result in answer["results"]:
        result.pop("elapsed_ms")
        for attempt in result["attempts"]:
            attempt.pop("elapsed_ms")
    # The two fastest: their order depends on timing.
    answer["suggested_chain"].sort()
    answer.pop("suggestion")
    return answer


def test_cli_json_matches_the_api(site: str, tmp_path: Path) -> None:
    config = write_config(tmp_path, CONFIG)
    url = f"{site}/protected"

    result = CliRunner().invoke(cli, ["probe", url, "--config", str(config), "--json"])

    assert result.exit_code == 0, result.output
    cli_answer = json.loads(result.stdout)
    api_answer = probe(CONFIG, url, format="yaml")  # the config file's format
    assert without_timings(cli_answer) == without_timings(api_answer)


def test_cli_prints_the_table_and_the_suggestion(site: str, tmp_path: Path) -> None:
    config = write_config(tmp_path, CONFIG, ".yaml")

    result = CliRunner().invoke(
        cli, ["probe", f"{site}/protected", "--config", str(config)]
    )

    assert result.exit_code == 0
    lines = result.stderr.splitlines()[1:]  # after the header
    assert lines[0].startswith("plain ")
    assert lines[0].split()[1:5] == ["403", "header", "cf-mitigated:", "challenge"]
    assert lines[1].startswith("chrome ")
    assert "through" in lines[1]
    assert ", 22 bytes" in lines[1]
    assert lines[2].startswith("safari *")
    assert "* not in your config" in result.stderr
    # The suggestion alone on stdout, in the config file's format.
    merged(CONFIG, yaml.safe_load(result.stdout))


def test_cli_names_the_browser_engines_not_tried(site: str, tmp_path: Path) -> None:
    config = write_config(tmp_path, with_solver(site))

    result = CliRunner().invoke(
        cli, ["probe", f"{site}/protected", "--config", str(config)]
    )

    assert result.exit_code == 0
    assert "Not tried (another engine got through; --all tries them): solver" in (
        result.stderr
    )


def test_cli_says_when_the_route_already_works(site: str, tmp_path: Path) -> None:
    config = write_config(tmp_path, CONFIG)

    result = CliRunner().invoke(
        cli, ["probe", f"{site}/ok", "--config", str(config), "--configured-only"]
    )

    assert result.exit_code == 0
    assert "already gets through with its first engine, plain" in result.stderr
    assert result.stdout == ""


def test_cli_exits_1_when_nothing_got_through(site: str, tmp_path: Path) -> None:
    config = write_config(tmp_path, CONFIG)

    result = CliRunner().invoke(
        cli,
        ["probe", f"{site}/never-clears", "--config", str(config), "--format", "toml"],
    )

    assert result.exit_code == 1
    assert "No engine got through" in result.stderr
    assert result.stdout == ""


def test_cli_refuses_private_targets_by_default(site: str) -> None:
    result = CliRunner().invoke(
        cli, ["probe", f"{site}/ok"], env={"KAKUREMINO_CONFIG": ""}
    )

    assert result.exit_code == 2
    assert "non-public address" in result.stderr


def test_cli_refuses_an_invalid_url() -> None:
    result = CliRunner().invoke(
        cli, ["probe", "not a url"], env={"KAKUREMINO_CONFIG": ""}
    )

    assert result.exit_code == 2
    assert "invalid request: url" in result.stderr
