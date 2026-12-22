import re

import pytest
from fastapi.testclient import TestClient

from kakuremino.api import create_app
from kakuremino.config import Config
from kakuremino.core.metrics import escape

# The format's grammar for one line: a comment, or a sample with optional labels and a number.
SAMPLE = re.compile(
    r'^[a-zA-Z_:][a-zA-Z0-9_:]*(\{([a-zA-Z_][a-zA-Z0-9_]*="([^"\\\n]|\\[\\"n])*",?)*\})? '
    r"(-?[0-9.e+-]+|\+Inf|NaN)$"
)


def metrics(client: TestClient) -> str:
    response = client.get("/api/v1/metrics")
    assert response.status_code == 200
    assert (
        response.headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"
    )
    for line in response.text.splitlines():
        assert line.startswith(("# HELP ", "# TYPE ")) or SAMPLE.match(line), line
    return response.text


def samples(text: str) -> dict[str, float]:
    return {
        line.rsplit(" ", 1)[0]: float(line.rsplit(" ", 1)[1])
        for line in text.splitlines()
        if not line.startswith("#")
    }


def test_counts_fetches_and_attempts(config: Config, site: str) -> None:
    with TestClient(create_app(config)) as client:
        client.post("/api/v1/fetch", json={"url": f"{site}/ok"})
        client.post("/api/v1/fetch", json={"url": f"{site}/protected"})
        client.post("/api/v1/fetch", json={"url": f"{site}/never-clears"})
        values = samples(metrics(client))

    assert values['kakuremino_fetches_total{outcome="through"}'] == 2
    assert values['kakuremino_fetches_total{outcome="blocked"}'] == 1
    assert values['kakuremino_attempts_total{engine="plain",outcome="through"}'] == 1
    challenge = 'reason="header cf-mitigated: challenge"'
    assert (
        values[
            f'kakuremino_attempts_total{{engine="plain",outcome="blocked",{challenge}}}'
        ]
        == 2
    )
    assert values['kakuremino_attempts_total{engine="browser",outcome="through"}'] == 1


def test_counts_failed_fetches_and_errors(config: Config) -> None:
    # Nothing listens on port 9: every engine fails.
    config.allow_private_targets = True
    with TestClient(create_app(config)) as client:
        client.post("/api/v1/fetch", json={"url": "http://127.0.0.1:9/"})
        values = samples(metrics(client))

    assert values['kakuremino_fetches_total{outcome="failed"}'] == 1
    assert values['kakuremino_attempts_total{engine="plain",outcome="error"}'] == 1
    assert values['kakuremino_attempts_total{engine="browser",outcome="error"}'] == 1


def test_attempt_durations_are_a_cumulative_histogram(
    config: Config, site: str
) -> None:
    with TestClient(create_app(config)) as client:
        for _ in range(3):
            client.post("/api/v1/fetch", json={"url": f"{site}/ok"})
        values = samples(metrics(client))

    buckets = [
        value
        for key, value in values.items()
        if key.startswith('kakuremino_attempt_seconds_bucket{engine="plain"')
    ]
    assert buckets == sorted(buckets)  # Each bucket counts everything below its bound.
    assert (
        buckets[-1] == values['kakuremino_attempt_seconds_count{engine="plain"}'] == 3
    )
    assert 'kakuremino_attempt_seconds_bucket{engine="plain",le="+Inf"}' in values
    assert values['kakuremino_attempt_seconds_sum{engine="plain"}'] >= 0


def test_gauges(site: str) -> None:
    config = Config.model_validate(
        {
            "allow_private_targets": True,
            "engines": {
                "plain": {"type": "curl_cffi"},
                "solver": {"type": "flaresolverr", "url": site, "reuse_minutes": 30},
            },
            "routes": [
                {"hosts": ["*"], "chain": ["plain", "solver"], "remember": True}
            ],
            "proxy_pools": {"vpn": {"sources": [{"urls": ["http://192.0.2.1:8080"]}]}},
        }
    )
    with TestClient(create_app(config)) as client:
        client.post("/api/v1/fetch", json={"url": f"{site}/needs-clearance"})
        values = samples(metrics(client))

    assert values["kakuremino_remembered_hosts"] == 1
    assert values["kakuremino_reusable_challenges"] == 1
    assert values['kakuremino_proxies{pool="vpn",state="ok"}'] == 1
    assert values['kakuremino_proxies{pool="vpn",state="benched"}'] == 0
    assert any(key.startswith("kakuremino_info{version=") for key in values)


def test_a_reused_challenge_counts_as_its_own_engine(site: str) -> None:
    config = Config.model_validate(
        {
            "allow_private_targets": True,
            "engines": {
                "solver": {"type": "flaresolverr", "url": site, "reuse_minutes": 30}
            },
        }
    )
    with TestClient(create_app(config)) as client:
        for _ in range(2):
            client.post("/api/v1/fetch", json={"url": f"{site}/needs-clearance"})
        values = samples(metrics(client))

    assert values['kakuremino_attempts_total{engine="solver",outcome="through"}'] == 1
    assert (
        values['kakuremino_attempts_total{engine="solver (reused)",outcome="through"}']
        == 1
    )


def test_never_a_host_or_url(config: Config, site: str) -> None:
    with TestClient(create_app(config)) as client:
        client.post("/api/v1/fetch", json={"url": f"{site}/protected"})
        text = metrics(client)

    assert "127.0.0.1" not in text
    assert "/protected" not in text


def test_label_values_are_escaped() -> None:
    assert escape('a\\b"c\nd') == 'a\\\\b\\"c\\nd'


def test_api_key_required(
    config: Config, site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KAKUREMINO_API_KEYS", "test-key-test-key-test-key-test-key")
    with TestClient(create_app(config)) as client:
        assert client.get("/api/v1/metrics").status_code == 401
        authorized = {"Authorization": "Bearer test-key-test-key-test-key-test-key"}
        assert client.get("/api/v1/metrics", headers=authorized).status_code == 200
