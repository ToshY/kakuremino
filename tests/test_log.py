import json
import logging
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from kakuremino.api import create_app
from kakuremino.config import Config
from kakuremino.log import (
    JSONFormatter,
    TextFormatter,
    configure_logging,
    fields,
    trace_id,
)


def record(message: str = "hello", **values: object) -> logging.LogRecord:
    record = logging.LogRecord(
        "kakuremino.test", logging.INFO, __file__, 1, message, None, None
    )
    record.__dict__.update(fields(**values))
    return record


def test_json_formatter() -> None:
    token = trace_id.set("abc")
    try:
        line = JSONFormatter().format(
            record(url="https://example.com", attempts=[{"a": 1}])
        )
    finally:
        trace_id.reset(token)

    entry = json.loads(line)
    assert entry["level"] == "INFO"
    assert entry["logger"] == "kakuremino.test"
    assert entry["message"] == "hello"
    assert entry["trace_id"] == "abc"
    assert entry["url"] == "https://example.com"
    assert entry["attempts"] == [{"a": 1}]
    assert entry["time"].endswith("+00:00")


def test_text_formatter() -> None:
    line = TextFormatter().format(record(status=200))

    assert "INFO" in line and "kakuremino.test: hello" in line and "status=200" in line


def test_uvicorn_access_log_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    root = logging.getLogger()
    saved = root.handlers[:], root.level
    monkeypatch.setenv("KAKUREMINO_LOG_FORMAT", "json")
    try:
        configure_logging()
        assert logging.getLogger("uvicorn.access").propagate is False
        assert logging.getLogger("uvicorn.error").propagate is True
    finally:
        root.handlers, level = saved
        root.setLevel(level)


def test_invalid_log_format(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KAKUREMINO_LOG_FORMAT", "xml")
    with pytest.raises(ValueError, match="json"):
        configure_logging()


@pytest.fixture
def client(config: Config) -> Iterator[TestClient]:
    with TestClient(create_app(config)) as client:
        yield client


def access_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "kakuremino.access"]


def test_requests_are_logged_with_a_trace_id(
    client: TestClient, site: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        response = client.post("/api/v1/fetch", json={"url": f"{site}/protected"})

    request_id = response.headers["x-request-id"]
    [access] = access_records(caplog)
    assert access.fields["trace_id"] == request_id  # type: ignore[attr-defined]
    assert access.fields["path"] == "/api/v1/fetch"  # type: ignore[attr-defined]
    assert access.fields["status"] == 200  # type: ignore[attr-defined]

    [fetched] = [r for r in caplog.records if r.getMessage() == "fetched"]
    summary = fetched.fields  # type: ignore[attr-defined]
    assert summary["engine"] == "browser"
    assert [a["engine"] for a in summary["attempts"]] == ["plain", "browser"]
    assert summary["attempts"][0]["blocked"] == "header cf-mitigated: challenge"


def test_api_key_in_path_is_not_logged(
    client: TestClient,
    site: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KAKUREMINO_API_KEYS", "super-secret")
    with caplog.at_level(logging.INFO):
        client.post(
            "/flaresolverr/super-secret/v1",
            json={"cmd": "request.get", "url": f"{site}/ok"},
        )

    [access] = access_records(caplog)
    assert access.fields["path"] == "/flaresolverr/{api_key}/v1"  # type: ignore[attr-defined]
    # The test client's HTTP library logs the URL it calls; only Kakuremino's logs matter.
    ours = [r for r in caplog.records if r.name.startswith("kakuremino")]
    assert ours
    assert all("super-secret" not in JSONFormatter().format(r) for r in ours)


@pytest.mark.parametrize(
    ("path", "logged"),
    [
        ("/flaresolverr/super-secret/v1/", "/flaresolverr/***/v1/"),
        ("/flaresolverr/super-secret/v2", "/flaresolverr/***/v2"),
        ("/flaresolverr/super-secret", "/flaresolverr/***"),
        ("/nothing/here", "/nothing/here"),
    ],
)
def test_api_key_in_an_unmatched_path_is_not_logged(
    client: TestClient, caplog: pytest.LogCaptureFixture, path: str, logged: str
) -> None:
    with caplog.at_level(logging.INFO):
        client.post(path, json={}, follow_redirects=False)

    [access] = access_records(caplog)
    assert access.fields["path"] == logged  # type: ignore[attr-defined]
