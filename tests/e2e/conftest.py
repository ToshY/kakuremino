"""End-to-end tests of the Docker image (`task test:e2e`, compose.yaml profile e2e).

They only run when E2E_KAKUREMINO_URL is set (not a KAKUREMINO_* name: the unit tests' conftest
removes those).
"""

import json
import os
import time
import urllib.error
import urllib.request
from email.message import Message
from typing import Any

import pytest

KAKUREMINO_URL = os.environ.get("E2E_KAKUREMINO_URL", "")
FLARESOLVERR_URL = os.environ.get("E2E_FLARESOLVERR_URL", "")
PROMETHEUS_URL = os.environ.get("E2E_PROMETHEUS_URL", "")
API_KEY = os.environ.get("E2E_API_KEY", "")
CA_FILE = "/ca/kakuremino-ca.pem"  # the image's ca_dir, mounted read-only

collect_ignore_glob = [] if KAKUREMINO_URL else ["test_*.py"]


def wait_until_up(url: str, timeout: float = 180) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            with urllib.request.urlopen(url, timeout=5):
                return
        except (urllib.error.URLError, ConnectionError) as e:
            if time.monotonic() > deadline:
                raise TimeoutError(f"{url} not up after {timeout} s") from e
            time.sleep(1)


@pytest.fixture(scope="session", autouse=True)
def services_up() -> None:
    wait_until_up(f"{KAKUREMINO_URL}/api/v1/health")
    wait_until_up(f"{FLARESOLVERR_URL}/health")
    wait_until_up(f"{PROMETHEUS_URL}/-/ready")
    # The fake site (e2e-site) too: on a slow runner the first fetches came before it listened.
    wait_until_up("http://site:9000/ok")


def api(
    path: str, body: dict[str, Any] | None = None, api_key: str | None = API_KEY
) -> tuple[int, Message, bytes]:
    """(status, headers, body), also for error statuses. The headers stay a Message, whose
    lookups ignore case (uvicorn sends lowercase names)."""
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(
        f"{KAKUREMINO_URL}{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers=headers,
    )
    try:
        with urllib.request.urlopen(request, timeout=150) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.headers, e.read()
