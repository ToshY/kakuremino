"""The FlareSolverr-compatible API must look like FlareSolverr to its clients.

The fixtures in tests/fixtures/flaresolverr/ are responses recorded from a real FlareSolverr 3.5.2.
"""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from kakuremino.api import create_app
from kakuremino.config import Config

FIXTURES = Path(__file__).parent / "fixtures" / "flaresolverr"


def recorded(name: str) -> tuple[int, dict[str, Any]]:
    data = json.loads((FIXTURES / f"{name}.json").read_text())
    return data["http_status"], data["body"]


@pytest.fixture
def client(config: Config) -> Iterator[TestClient]:
    with TestClient(create_app(config)) as client:
        yield client


def test_request_get_matches_flaresolverr(client: TestClient, site: str) -> None:
    status, expected = recorded("request_get")
    response = client.post(
        "/flaresolverr/v1",
        json={"cmd": "request.get", "url": f"{site}/ok", "maxTimeout": 60000},
    )
    body = response.json()

    assert response.status_code == status
    assert body.keys() == expected.keys()
    assert body["solution"].keys() == expected["solution"].keys()
    assert body["status"] == "ok"
    assert body["message"] == "Challenge not detected!"
    assert body["solution"]["status"] == 200
    assert body["solution"]["url"] == f"{site}/ok"
    assert body["solution"]["response"] == "<html>real page</html>"
    for key in ("startTimestamp", "endTimestamp"):
        assert isinstance(body[key], int)


def test_challenge_solved_message(client: TestClient, site: str) -> None:
    response = client.post(
        "/flaresolverr/v1", json={"cmd": "request.get", "url": f"{site}/protected"}
    )

    assert response.json()["message"] == "Challenge solved!"


def test_still_blocked_is_an_error(client: TestClient, site: str) -> None:
    status, expected = recorded("invalid_cmd")
    response = client.post(
        "/flaresolverr/v1", json={"cmd": "request.get", "url": f"{site}/challenge"}
    )
    body = response.json()

    assert response.status_code == status
    assert body.keys() == expected.keys()
    assert body["status"] == "error"
    assert body["message"].startswith("Error solving the challenge")


def test_invalid_cmd_matches_flaresolverr(client: TestClient) -> None:
    status, expected = recorded("invalid_cmd")
    response = client.post(
        "/flaresolverr/v1", json={"cmd": "request.nope", "url": "https://x/"}
    )
    body = response.json()

    assert response.status_code == status
    assert body.keys() == expected.keys()
    assert body["message"] == expected["message"]


@pytest.mark.parametrize(
    ("body", "message"),
    [
        pytest.param(
            b"not json", "Error: The request body is not valid JSON.", id="json"
        ),
        pytest.param(
            b'{"url": "https://x/"}',
            "Error: Request parameter 'cmd' is mandatory.",
            id="missing-cmd",
        ),
        pytest.param(
            b'{"cmd": "request.get", "maxTimeout": "soon"}',
            "Error: Request parameter 'maxTimeout' is invalid: ",
            id="wrong-type",
        ),
    ],
)
def test_invalid_request_is_answered_like_flaresolverr(
    client: TestClient, body: bytes, message: str
) -> None:
    status, expected = recorded("invalid_cmd")
    response = client.post(
        "/flaresolverr/v1", content=body, headers={"Content-Type": "application/json"}
    )
    data = response.json()

    assert response.status_code == status  # 500, like FlareSolverr; not FastAPI's 422
    assert data.keys() == expected.keys()
    assert data["message"].startswith(message)


def test_wrong_key_is_refused_before_the_body_is_read(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KAKUREMINO_API_KEYS", "secret")

    response = client.post("/flaresolverr/wrong/v1", content=b"not json")

    assert response.status_code == 401
    assert response.json()["message"] == "Invalid API key."


def test_sessions_create_matches_flaresolverr(client: TestClient) -> None:
    status, expected = recorded("sessions_create")
    response = client.post("/flaresolverr/v1", json={"cmd": "sessions.create"})

    assert response.status_code == status
    assert response.json().keys() == expected.keys()


def test_request_post(client: TestClient, site: str) -> None:
    response = client.post(
        "/flaresolverr/v1",
        json={"cmd": "request.post", "url": f"{site}/form", "postData": "a=1&b=2"},
    )

    assert response.status_code == 200
    assert response.json()["solution"]["response"] == (
        "posted: a=1&b=2 (application/x-www-form-urlencoded)"
    )


def test_private_target_is_an_error(site: str) -> None:
    with TestClient(create_app(Config())) as client:
        response = client.post(
            "/flaresolverr/v1", json={"cmd": "request.get", "url": f"{site}/ok"}
        )

    assert response.status_code == 500
    assert "non-public address" in response.json()["message"]


def test_api_key_in_path(
    client: TestClient, site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KAKUREMINO_API_KEYS", "secret")
    payload = {"cmd": "request.get", "url": f"{site}/ok"}

    assert client.post("/flaresolverr/v1", json=payload).status_code == 401
    assert client.post("/flaresolverr/wrong/v1", json=payload).status_code == 401
    assert client.post("/flaresolverr/secret/v1", json=payload).status_code == 200


def test_cookies_match_flaresolverr(client: TestClient, site: str) -> None:
    _, expected = recorded("request_get_cookies")
    [expected_cookie] = expected["solution"]["cookies"]
    response = client.post(
        "/flaresolverr/v1", json={"cmd": "request.get", "url": f"{site}/cookies"}
    )
    cookies = response.json()["solution"]["cookies"]

    assert [c["name"] for c in cookies] == ["a", "b"]
    for cookie in cookies:
        assert cookie.keys() == expected_cookie.keys() | {"expiry"}
        assert cookie["domain"] == "127.0.0.1"


def test_flaresolverr_engine_cookies_and_user_agent_pass_through(site: str) -> None:
    config = Config.model_validate(
        {
            "allow_private_targets": True,
            "engines": {"solver": {"type": "flaresolverr", "url": site}},
            "routes": [{"hosts": ["*"], "chain": ["solver"]}],
        }
    )
    with TestClient(create_app(config)) as client:
        solution = client.post(
            "/flaresolverr/v1",
            json={"cmd": "request.get", "url": "https://example.com/"},
        ).json()["solution"]

    assert solution["userAgent"] == "Mozilla/5.0 Chrome/152.0.0.0"
    assert solution["cookies"] == [
        {
            "domain": "example.com",
            "expiry": 2139634080,
            "httpOnly": True,
            "name": "cf_clearance",
            "path": "/",
            "sameSite": "None",
            "secure": True,
            "value": "token",
        }
    ]


def test_cookies_from_redirects_are_kept(client: TestClient, site: str) -> None:
    response = client.post(
        "/flaresolverr/v1",
        json={"cmd": "request.get", "url": f"{site}/redirect-with-cookie"},
    )
    solution = response.json()["solution"]

    assert solution["url"] == f"{site}/cookies"
    assert [c["name"] for c in solution["cookies"]] == ["r", "a", "b"]
