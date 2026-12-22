import json
import time
from pathlib import Path

import pytest

from kakuremino.core.cookies import to_flaresolverr, to_set_cookie

FIXTURES = Path(__file__).parent / "fixtures" / "flaresolverr"


def test_round_trip_keeps_flaresolverr_cookies() -> None:
    recorded = json.loads((FIXTURES / "request_get_cookies.json").read_text())
    [cookie] = recorded["body"]["solution"]["cookies"]

    assert to_flaresolverr(to_set_cookie(cookie), "other.host") == cookie


def test_persistent_cookie() -> None:
    cookie = to_flaresolverr(
        "a=1; Domain=.example.com; Path=/x; Expires=Wed, 21 Oct 2037 07:28:00 GMT; "
        "Secure; HttpOnly; SameSite=strict",
        "www.example.com",
    )

    assert cookie == {
        "domain": "example.com",
        "expiry": 2139722880,
        "httpOnly": True,
        "name": "a",
        "path": "/x",
        "sameSite": "Strict",
        "secure": True,
        "value": "1",
    }
    assert to_flaresolverr(to_set_cookie(cookie), "x") == cookie


def test_defaults_and_max_age() -> None:
    cookie = to_flaresolverr("b=2; Max-Age=60", "www.example.com")

    assert cookie is not None
    assert cookie["domain"] == "www.example.com"
    assert cookie["path"] == "/"
    assert cookie["sameSite"] == "Lax"
    assert cookie["secure"] is False
    assert abs(cookie["expiry"] - (time.time() + 60)) < 5


@pytest.mark.parametrize("line", ["", "=nameless", "; Path=/"])
def test_nameless_cookie_is_dropped(line: str) -> None:
    assert to_flaresolverr(line, "example.com") is None
