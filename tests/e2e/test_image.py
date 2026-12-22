import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from http.client import HTTPResponse
from pathlib import Path
from typing import Any

import kakuremino
from tests.e2e.conftest import API_KEY, CA_FILE, PROMETHEUS_URL, api

PROXY_URL = os.environ.get("E2E_PROXY_URL", "")
# The fake site on the Compose network, under one name per route in kakuremino.yaml.
SITE = "http://site:9000"
TLS_SITE = "https://tls-site:9443"
SOLVER_SITE = "http://solver-site:9000"


def test_health_reports_the_version() -> None:
    status, _, body = api("/api/v1/health", api_key=None)

    assert status == 200
    assert json.loads(body) == {"status": "ok", "version": kakuremino.__version__}


def test_fetch_needs_the_api_key() -> None:
    status, _, _ = api("/api/v1/fetch", {"url": f"{SITE}/ok"}, api_key=None)

    assert status == 401


def test_browser_impersonation_passes_where_plain_curl_is_blocked() -> None:
    status, _, body = api("/api/v1/fetch", {"url": f"{SITE}/protected"})

    result = json.loads(body)
    assert status == 200
    assert result["body"] == "<html>real page</html>"
    assert [(a["engine"], a["status"]) for a in result["attempts"]] == [
        ("plain", 403),
        ("browser", 200),
    ]


def test_raw_fetch() -> None:
    url = urllib.parse.quote(f"{SITE}/protected", safe="")
    status, headers, body = api(f"/api/v1/fetch?url={url}")

    assert status == 200
    assert body == b"<html>real page</html>"
    assert headers["X-Kakuremino-Engine"] == "browser"


def test_probe_finds_the_engines_that_get_through() -> None:
    status, _, body = api("/api/v1/probe", {"url": f"{SITE}/protected"})

    answer = json.loads(body)
    assert status == 200
    through = {r["engine"]: r["through"] for r in answer["results"]}
    # Every curl engine, the extras (firefox_go sets a JA3 on the image's curl_cffi too),
    # and the solver left out because Chrome got through.
    assert through == {
        "plain": False,
        "browser": True,
        "insecure": True,
        "safari": False,
        "mobile": True,
        "firefox_go": False,
    }
    assert answer["not_tried"] == ["solver"]
    assert answer["route"]["first_engine_through"] is False
    assert 'hosts = ["site"]' in answer["suggestion"]


def test_real_flaresolverr_engine_from_environment_variables() -> None:
    # The solver engine is defined only by KAKUREMINO_ENGINES__SOLVER__* in compose.yaml.
    _, _, engines = api("/api/v1/engines")
    solver = next(e for e in json.loads(engines)["engines"] if e["name"] == "solver")
    assert solver["type"] == "flaresolverr"

    status, _, body = api("/api/v1/fetch", {"url": f"{SOLVER_SITE}/ok", "timeout": 120})

    result = json.loads(body)
    assert status == 200
    assert result["engine"] == "solver"
    assert "real page" in result["body"]  # rendered by FlareSolverr's Chrome


def test_engines_health_asks_the_real_flaresolverr() -> None:
    # Pins that FlareSolverr answers /health the way the solver engine's check expects.
    assert api("/api/v1/engines/health", api_key=None)[0] == 401
    status, _, body = api("/api/v1/engines/health")

    engines = {e["name"]: e for e in json.loads(body)["engines"]}
    assert status == 200
    assert engines["solver"]["healthy"] is True, engines["solver"]["error"]
    assert engines["solver"]["elapsed_ms"] is not None
    # curl_cffi engines have nothing of their own to check.
    assert [engines[name]["healthy"] for name in ("plain", "browser", "insecure")] == [
        None,
        None,
        None,
    ]


def test_flaresolverr_compatible_api() -> None:
    status, _, body = api(
        f"/flaresolverr/{API_KEY}/v1",
        {"cmd": "request.get", "url": f"{SITE}/protected"},
        api_key=None,
    )

    result = json.loads(body)
    assert status == 200
    assert result["status"] == "ok"
    assert result["solution"]["status"] == 200
    assert "real page" in result["solution"]["response"]


def proxy_get(
    url: str, credentials: str | None, context: ssl.SSLContext | None = None
) -> HTTPResponse | urllib.error.HTTPError:
    proxy = PROXY_URL
    if credentials:
        proxy = proxy.replace("http://", f"http://{credentials}@", 1)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy}),
        urllib.request.HTTPSHandler(context=context or ssl.create_default_context()),
    )
    try:
        response: HTTPResponse = opener.open(url, timeout=30)
        return response
    except urllib.error.HTTPError as e:
        return e


def test_forward_proxy_needs_the_api_key() -> None:
    with proxy_get(f"{SITE}/ok", credentials=None) as response:
        assert response.status == 407

    with proxy_get(f"{SITE}/protected", credentials=f"user:{API_KEY}") as response:
        assert response.status == 200
        assert response.read() == b"<html>real page</html>"
        assert response.headers["X-Kakuremino-Engine"] == "browser"


def test_forward_proxy_https_with_the_persisted_ca() -> None:
    _, _, served_ca = api("/api/v1/ca.pem", api_key=None)
    assert served_ca == Path(CA_FILE).read_bytes()
    context = ssl.create_default_context(cadata=served_ca.decode())

    with proxy_get(
        f"{TLS_SITE}/protected", credentials=f"user:{API_KEY}", context=context
    ) as response:
        assert response.status == 200
        assert response.read() == b"<html>real page</html>"
        assert response.headers["X-Kakuremino-Engine"] == "insecure"


def prometheus(path: str) -> Any:
    with urllib.request.urlopen(f"{PROMETHEUS_URL}{path}", timeout=10) as response:
        return json.loads(response.read())["data"]


def test_a_real_prometheus_reads_the_metrics() -> None:
    api("/api/v1/fetch", {"url": f"{SITE}/protected"})
    query = urllib.parse.quote('kakuremino_fetches_total{outcome="through"}')

    # Prometheus scrapes every second: wait for a scrape after the fetch.
    deadline = time.monotonic() + 60
    while not prometheus(f"/api/v1/query?query={query}")["result"]:
        if time.monotonic() > deadline:
            break
        time.sleep(1)

    [target] = prometheus("/api/v1/targets")["activeTargets"]
    # A line Prometheus can't parse fails the whole scrape: health "down" with the parse error.
    assert target["health"] == "up", target["lastError"]
    for metric in (
        "kakuremino_info",
        "kakuremino_attempts_total",
        "kakuremino_attempt_seconds_bucket",
        "kakuremino_attempt_seconds_sum",
        "kakuremino_remembered_hosts",
    ):
        assert prometheus(f"/api/v1/query?query={metric}")["result"], metric
