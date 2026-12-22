import json
from pathlib import Path
from typing import Any

import yaml
from click.testing import CliRunner
from fastapi.testclient import TestClient

from kakuremino.api import create_app
from kakuremino.cli import cli
from kakuremino.config import Config, load_config

# The shared `config` fixture: engines "plain" and "browser" (Chrome), one route trying plain, then browser.


def engines_tried(answer: dict[str, Any]) -> list[str]:
    return [attempt["engine"] for attempt in answer["attempts"]]


def test_engines_replace_the_route(config: Config, site: str) -> None:
    with TestClient(create_app(config)) as client:
        routed = client.post("/api/v1/fetch", json={"url": f"{site}/protected"}).json()
        chosen = client.post(
            "/api/v1/fetch", json={"url": f"{site}/protected", "engines": ["browser"]}
        ).json()

    assert engines_tried(routed) == ["plain", "browser"]
    assert engines_tried(chosen) == ["browser"]
    assert chosen["body"] == "<html>real page</html>"


def test_unknown_engines_are_refused(config: Config, site: str) -> None:
    with TestClient(create_app(config)) as client:
        response = client.post(
            "/api/v1/fetch", json={"url": f"{site}/ok", "engines": ["browser", "nope"]}
        )

    assert response.status_code == 422
    assert response.json()["detail"] == (
        "unknown engine(s) ['nope']; configured: ['plain', 'browser']"
    )


def test_an_empty_list_is_refused(config: Config, site: str) -> None:
    with TestClient(create_app(config)) as client:
        response = client.post(
            "/api/v1/fetch", json={"url": f"{site}/ok", "engines": []}
        )

    assert response.status_code == 422


def test_get_takes_engines_as_a_repeatable_parameter(config: Config, site: str) -> None:
    with TestClient(create_app(config)) as client:
        response = client.get(
            "/api/v1/fetch",
            params=[
                ("url", f"{site}/protected"),
                ("engine", "browser"),
                ("engine", "plain"),
            ],
        )

    assert response.status_code == 200
    assert response.headers["X-Kakuremino-Attempts"] == "browser=200"


def test_an_explicit_list_leaves_the_engine_memory_alone(
    config: Config, site: str
) -> None:
    config.routes[0].remember = True
    with TestClient(create_app(config)) as client:
        client.post(
            "/api/v1/fetch", json={"url": f"{site}/protected", "engines": ["browser"]}
        )
        routed = client.post("/api/v1/fetch", json={"url": f"{site}/protected"}).json()

    # Nothing was remembered from the explicit request, so the route starts at its front.
    assert engines_tried(routed) == ["plain", "browser"]


def test_cli_engine_option_and_request_field_match_the_api(
    config: Config, site: str, tmp_path: Path
) -> None:
    config_file = tmp_path / "kakuremino.yaml"
    config_file.write_text(
        yaml.safe_dump(config.model_dump(mode="json"), sort_keys=False)
    )
    request = {"url": f"{site}/protected", "engines": ["browser"]}
    with TestClient(create_app(load_config(config_file))) as client:
        api = client.post("/api/v1/fetch", json=request).json()

    by_option = CliRunner().invoke(
        cli,
        [
            "fetch",
            f"{site}/protected",
            "-e",
            "browser",
            "--json",
            "--config",
            str(config_file),
        ],
    )
    by_field = CliRunner().invoke(
        cli,
        [
            "fetch",
            "--request",
            json.dumps(request),
            "--json",
            "--config",
            str(config_file),
        ],
    )

    for result in (by_option, by_field):
        assert result.exit_code == 0
        assert (
            engines_tried(json.loads(result.stdout))
            == engines_tried(api)
            == ["browser"]
        )


def test_cli_refuses_unknown_engines(config: Config, site: str, tmp_path: Path) -> None:
    config_file = tmp_path / "kakuremino.yaml"
    config_file.write_text(
        yaml.safe_dump(config.model_dump(mode="json"), sort_keys=False)
    )

    result = CliRunner().invoke(
        cli, ["fetch", f"{site}/ok", "-e", "nope", "--config", str(config_file)]
    )

    assert result.exit_code == 2
    assert (
        "unknown engine(s) ['nope']; configured: ['plain', 'browser']" in result.output
    )
