import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from kakuremino.api import create_app
from kakuremino.cli import cli
from kakuremino.config import load_config

CONFIG = """
allow_private_targets = true

[engines.plain]
type = "curl_cffi"

[[routes]]
hosts = ["*"]
chain = ["plain"]
"""


def test_fetch_prints_body_and_attempts(site: str, tmp_path: Path) -> None:
    config = tmp_path / "kakuremino.toml"
    config.write_text(CONFIG)

    result = CliRunner().invoke(cli, ["fetch", f"{site}/ok", "--config", str(config)])

    assert result.exit_code == 0
    assert result.stdout == "<html>real page</html>"
    assert result.stderr.startswith("plain: 200 ok")


def test_fetch_exits_1_when_blocked(site: str, tmp_path: Path) -> None:
    config = tmp_path / "kakuremino.toml"
    config.write_text(CONFIG)

    result = CliRunner().invoke(
        cli, ["fetch", f"{site}/protected", "--config", str(config)]
    )

    assert result.exit_code == 1
    assert "plain: 403 header cf-mitigated: challenge" in result.stderr


def test_fetch_refuses_private_target_by_default(site: str) -> None:
    result = CliRunner().invoke(
        cli, ["fetch", f"{site}/ok"], env={"KAKUREMINO_CONFIG": ""}
    )

    assert result.exit_code == 2  # an error, not "still blocked"
    assert "non-public address" in result.stderr


@pytest.fixture
def config_file(tmp_path: Path) -> Path:
    path = tmp_path / "kakuremino.toml"
    path.write_text(CONFIG)
    return path


def without_timings(answer: dict[str, Any]) -> dict[str, Any]:
    for attempt in answer["attempts"]:
        attempt.pop("elapsed_ms")
    # Two requests: the site's Date header differs when they fall in different seconds.
    answer["headers"].pop("date")
    return answer


def test_fetch_json_matches_the_api(site: str, config_file: Path) -> None:
    request = {
        "url": f"{site}/form",
        "method": "POST",
        "body": "a=1",
        "headers": {"Content-Type": "application/x-www-form-urlencoded"},
    }
    result = CliRunner().invoke(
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
    with TestClient(create_app(load_config(config_file))) as client:
        api_answer = client.post("/api/v1/fetch", json=request).json()

    assert result.exit_code == 0
    cli_answer = json.loads(result.stdout)
    assert cli_answer["body"] == "posted: a=1 (application/x-www-form-urlencoded)"
    assert without_timings(cli_answer) == without_timings(api_answer)


@pytest.mark.parametrize("source", ["file", "stdin"])
def test_request_from_a_file_or_stdin(
    site: str, config_file: Path, tmp_path: Path, source: str
) -> None:
    request = json.dumps({"url": f"{site}/method", "method": "POST", "body": "x"})
    if source == "file":
        path = tmp_path / "request.json"
        path.write_text(request)
        args, stdin = ["--request", str(path)], None
    else:
        args, stdin = ["--request", "-"], request

    result = CliRunner().invoke(
        cli, ["fetch", *args, "--config", str(config_file)], input=stdin
    )

    assert result.exit_code == 0
    assert result.stdout == "POST x"


def test_invalid_request_names_the_field_without_its_value(config_file: Path) -> None:
    request = json.dumps({"url": "http://example.com/", "timeout": "hunter2"})

    result = CliRunner().invoke(
        cli, ["fetch", "--request", request, "--config", str(config_file)]
    )

    assert result.exit_code == 2
    assert "timeout" in result.stderr
    assert "hunter2" not in result.stderr


@pytest.mark.parametrize(
    "args", [[], ["http://example.com/", "--request", "{}"]], ids=["neither", "both"]
)
def test_url_or_request_exactly_one(args: list[str]) -> None:
    result = CliRunner().invoke(cli, ["fetch", *args])

    assert result.exit_code == 2
    assert "either a URL or --request" in result.stderr


def test_engines_matches_the_api(config_file: Path) -> None:
    result = CliRunner().invoke(cli, ["engines", "--config", str(config_file)])
    with TestClient(create_app(load_config(config_file))) as client:
        api_answer = client.get("/api/v1/engines").json()

    assert result.exit_code == 0
    assert json.loads(result.stdout) == api_answer


def test_serve_refuses_a_key_that_breaks_in_a_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KAKUREMINO_API_KEYS", "pass/word")

    result = CliRunner().invoke(cli, ["serve"])

    assert result.exit_code == 2
    assert "key 1 has characters other than" in result.output
    assert "openssl rand -hex 32" in result.output
    assert "pass/word" not in result.output
