import base64
from collections.abc import Iterator
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from kakuremino.api import APP_VERSION, create_app
from kakuremino.auth import InvalidApiKey
from kakuremino.config import Config, Route
from kakuremino.engines.curl_cffi_engine import CurlCffiEngineConfig


@pytest.fixture
def client(config: Config) -> Iterator[TestClient]:
    with TestClient(create_app(config)) as client:
        yield client


def test_health(client: TestClient) -> None:
    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": APP_VERSION}


def test_fetch_first_engine_succeeds(client: TestClient, site: str) -> None:
    data = client.post("/api/v1/fetch", json={"url": f"{site}/ok"}).json()

    assert data["status"] == 200
    assert data["body"] == "<html>real page</html>"
    assert data["body_encoding"] == "text"
    assert data["engine"] == "plain"
    assert [(a["engine"], a["status"], a["blocked"]) for a in data["attempts"]] == [
        ("plain", 200, None)
    ]


def test_fetch_falls_back_when_blocked(client: TestClient, site: str) -> None:
    data = client.post("/api/v1/fetch", json={"url": f"{site}/protected"}).json()

    assert data["status"] == 200
    assert data["engine"] == "browser"
    assert data["blocked"] is None
    assert [(a["engine"], a["status"], a["blocked"]) for a in data["attempts"]] == [
        ("plain", 403, "header cf-mitigated: challenge"),
        ("browser", 200, None),
    ]


def test_fetch_returns_last_response_when_all_blocked(
    client: TestClient, site: str
) -> None:
    data = client.post("/api/v1/fetch", json={"url": f"{site}/challenge"}).json()

    assert data["engine"] == "browser"
    assert data["blocked"] == "Cloudflare challenge"
    assert len(data["attempts"]) == 2


def test_fetch_follows_redirects(client: TestClient, site: str) -> None:
    data = client.post("/api/v1/fetch", json={"url": f"{site}/redirect"}).json()

    assert data["url"] == f"{site}/ok"
    assert data["body"] == "<html>real page</html>"


def test_fetch_without_following_redirects(client: TestClient, site: str) -> None:
    payload = {"url": f"{site}/redirect", "follow_redirects": False}
    data = client.post("/api/v1/fetch", json=payload).json()

    assert data["status"] == 302
    assert data["headers"]["location"] == "/ok"


def test_fetch_binary_is_base64(client: TestClient, site: str) -> None:
    data = client.post("/api/v1/fetch", json={"url": f"{site}/binary"}).json()

    assert data["body_encoding"] == "base64"
    assert base64.b64decode(data["body"]) == b"\x89PNG\r\n\x1a\n\x00\xff"


def test_fetch_lists_each_cookie_on_its_own(client: TestClient, site: str) -> None:
    # `headers` joins them with ", ", which the commas in cookie dates make ambiguous.
    data = client.post("/api/v1/fetch", json={"url": f"{site}/cookies"}).json()

    assert data["cookies"] == [
        "a=1; Expires=Wed, 21 Oct 2037 07:28:00 GMT; Path=/",
        "b=2; Expires=Thu, 22 Oct 2037 07:28:00 GMT; Path=/",
    ]


def test_browser_engine_replaces_client_user_agent(
    client: TestClient, site: str
) -> None:
    config = Config(
        allow_private_targets=True,
        engines={"browser": CurlCffiEngineConfig(impersonate="chrome")},
        routes=[Route(hosts=["*"], chain=["browser"])],
    )
    with TestClient(create_app(config)) as browser_client:
        payload = {"url": f"{site}/echo-ua", "headers": {"User-Agent": "my-scraper"}}
        data = browser_client.post("/api/v1/fetch", json=payload).json()

    assert "Chrome" in data["body"]


def test_plain_engine_keeps_client_user_agent(client: TestClient, site: str) -> None:
    payload = {"url": f"{site}/echo-ua", "headers": {"User-Agent": "my-scraper"}}
    data = client.post("/api/v1/fetch", json=payload).json()

    assert data["body"] == "my-scraper"


def test_fetch_raw(client: TestClient, site: str) -> None:
    response = client.get("/api/v1/fetch", params={"url": f"{site}/protected"})

    assert response.status_code == 200
    assert response.text == "<html>real page</html>"
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["x-kakuremino-engine"] == "browser"
    assert response.headers["x-kakuremino-attempts"] == "plain=403, browser=200"
    # Opened in a browser, the target's page can't run scripts on Kakuremino's origin.
    assert response.headers["content-security-policy"] == "sandbox"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_private_target_refused(site: str) -> None:
    with TestClient(create_app(Config())) as client:
        response = client.post("/api/v1/fetch", json={"url": f"{site}/ok"})

    assert response.status_code == 403
    assert "non-public address" in response.json()["detail"]


def test_redirect_to_private_target_refused(
    site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Pretend 127.0.0.1 is public, so only the redirect hop to [::1] is private.
    monkeypatch.setattr(
        "kakuremino.core.safety._is_public", lambda address: address != "::1"
    )
    with TestClient(create_app(Config())) as client:
        response = client.post(
            "/api/v1/fetch", json={"url": f"{site}/redirect-private"}
        )

    assert response.status_code == 403
    assert "::1" in response.json()["detail"]


def test_no_route(site: str) -> None:
    config = Config(
        allow_private_targets=True,
        routes=[Route(hosts=["*.example.com"], chain=["chrome"])],
    )
    with TestClient(create_app(config)) as client:
        response = client.post("/api/v1/fetch", json={"url": f"{site}/ok"})

    assert response.status_code == 403
    assert "no route" in response.json()["detail"]


def test_all_engines_fail(client: TestClient) -> None:
    # Port 9 (discard) is closed on the test machine, so every engine gets a connection error.
    response = client.post(
        "/api/v1/fetch", json={"url": "http://127.0.0.1:9/", "timeout": 5}
    )

    assert response.status_code == 502
    detail = response.json()["detail"]
    assert detail["error"] == "every engine failed"
    assert [a["engine"] for a in detail["attempts"]] == ["plain", "browser"]
    assert all(a["error"] for a in detail["attempts"])


def test_api_key_required_when_configured(
    client: TestClient, site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KAKUREMINO_API_KEYS", "secret-1, secret-2")
    url = f"{site}/ok"

    missing = client.post("/api/v1/fetch", json={"url": url})
    assert missing.status_code == 401
    assert missing.headers["www-authenticate"] == 'Bearer realm="kakuremino"'
    wrong = {"Authorization": "Bearer nope"}
    assert (
        client.post("/api/v1/fetch", json={"url": url}, headers=wrong).status_code
        == 401
    )
    right = {"Authorization": "Bearer secret-2"}
    assert (
        client.post("/api/v1/fetch", json={"url": url}, headers=right).status_code
        == 200
    )
    assert client.get("/api/v1/health").status_code == 200


def test_invalid_url_rejected(client: TestClient) -> None:
    assert client.post("/api/v1/fetch", json={"url": "not a url"}).status_code == 422


def test_engines(site: str) -> None:
    config = Config(
        engines={
            "browser": CurlCffiEngineConfig(impersonate="chrome"),
            "proxied": CurlCffiEngineConfig(
                proxy="http://user:hunter2@proxy.example:3128"
            ),
        },
        routes=[
            Route(hosts=["*.example.com"], chain=["proxied"]),
            Route(hosts=["*"], chain=["browser"]),
        ],
    )
    with TestClient(create_app(config)) as client:
        data = client.get("/api/v1/engines").json()

    assert [(e["name"], e["type"]) for e in data["engines"]] == [
        ("browser", "curl_cffi"),
        ("proxied", "curl_cffi"),
    ]
    assert data["engines"][0]["settings"]["impersonate"] == "chrome"
    assert (
        data["engines"][1]["settings"]["proxy"] == "http://user:***@proxy.example:3128"
    )
    assert "hunter2" not in str(data)
    assert data["routes"] == [
        {"hosts": ["*.example.com"], "chain": ["proxied"]},
        {"hosts": ["*"], "chain": ["browser"]},
    ]


def test_engines_requires_api_key(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KAKUREMINO_API_KEYS", "secret")

    assert client.get("/api/v1/engines").status_code == 401
    headers = {"Authorization": "Bearer secret"}
    assert client.get("/api/v1/engines", headers=headers).status_code == 200


@pytest.mark.parametrize("method", ["get", "post"])
def test_target_url_with_its_own_query_string(
    client: TestClient, site: str, method: str
) -> None:
    target = f"{site}/echo-path?q=pasta+bake&page=2"
    if method == "get":
        response = client.get("/api/v1/fetch?url=" + quote(target, safe=""))
        body = response.text
    else:
        body = client.post("/api/v1/fetch", json={"url": target}).json()["body"]

    assert body == "/echo-path?q=pasta+bake&page=2"


def test_default_chain_falls_back_from_firefox_to_chrome(site: str) -> None:
    # The fake site's /protected only lets Chrome through.
    with TestClient(create_app(Config(allow_private_targets=True))) as client:
        data = client.post("/api/v1/fetch", json={"url": f"{site}/protected"}).json()

    assert [(a["engine"], a["status"]) for a in data["attempts"]] == [
        ("firefox", 403),
        ("chrome", 200),
    ]


@pytest.mark.parametrize(
    "keys",
    ["good-key, bad/key", "a@b", "key:with:colons", "spa ce"],
    ids=["slash", "at", "colon", "space"],
)
def test_keys_that_break_in_a_url_are_refused(
    config: Config, monkeypatch: pytest.MonkeyPatch, keys: str
) -> None:
    monkeypatch.setenv("KAKUREMINO_API_KEYS", keys)

    with pytest.raises(InvalidApiKey, match="openssl rand -hex 32") as error:
        create_app(config)
    assert all(key.strip() not in str(error.value) for key in keys.split(","))


def test_url_safe_keys_are_accepted(
    config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(
        "KAKUREMINO_API_KEYS",
        # Spaces around a key are trimmed.
        "0f3a9c0f3a9c0f3a9c0f3a9c0f3a9c0f , Kx_9-tYKx_9-tYKx_9-tYKx_9-tYKx_9-tY",
    )

    create_app(config)


def test_short_keys_are_refused(
    config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KAKUREMINO_API_KEYS", "0f3a9c0f3a9c0f3a9c0f3a9c0f3a9c0f, short")

    with pytest.raises(InvalidApiKey, match="key 2 is shorter than 32") as error:
        create_app(config)
    assert "short" not in str(error.value).replace("shorter", "")
