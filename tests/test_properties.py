"""Properties of the code that parses input Kakuremino doesn't control, checked on generated input.

Normal runs use few examples with a fixed seed (profile "ci" in conftest.py); `task fuzz` runs many.
"""

import asyncio
import base64
from typing import Any
from urllib.parse import quote, urlsplit

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from kakuremino.core.cookies import to_flaresolverr, to_set_cookie
from kakuremino.core.detect import CHALLENGE_MARKERS, detect_block
from kakuremino.core.models import HEADER_NAME, EngineResponse, FetchRequest
from kakuremino.core.proxy_pool import check_proxy_url, parse_proxy_list
from kakuremino.core.safety import TargetNotAllowed, check_target, normalize_url
from kakuremino.engines.curl_cffi_engine import _redirect_url
from kakuremino.forward_proxy import (
    ProxyError,
    _check_proxy_auth,
    _parse_authority,
    _request_url,
)
from kakuremino.schemas import redact

KEY = "test-key-test-key-test-key-test-key"

# --- URLs: normalize_url and check_target ------------------------------------------------------

# Characters that parsers read differently: escapes, international letters, look-alikes, separators.
HOST_PIECES = st.sampled_from(
    [
        "a", "example", "%61", "%2e", "%00", "%", "ß", "ⓐ", "Ａ", "ı", "xn--zca", "-",
        ".", "..", "@", ":", "[", "]", "\\", "#", "?", "/", " ", "\t", "\n", "127", "0x7f",
        "0177", "1", "::1", "::ffff:127.0.0.1", "64:ff9b::a00:1",
    ]
)  # fmt: skip
HOSTS = st.lists(HOST_PIECES, min_size=1, max_size=6).map("".join)
URLS = st.one_of(
    st.builds(
        lambda scheme, userinfo, host, port, path: f"{scheme}://{userinfo}{host}{port}{path}",
        st.sampled_from(["http", "https", "HTTP", "hTtPs", "ftp", "file", ""]),
        st.sampled_from(["", "user@", "user:pass@", "a@b@", "%40@"]),
        HOSTS,
        st.sampled_from(
            ["", ":80", ":0", ":65535", ":65536", ":99999", ":-1", ":x", ":"]
        ),
        st.sampled_from(["", "/", "/a b", "/%2e%2e/", "?q=1", "#f", "/../x"]),
    ),
    st.text(max_size=60),
)


def checked_host(url: str) -> str:
    return asyncio.run(check_target(url, allow_private=True)).host


@given(URLS)
@example("http://%61.example/")
@example("http://ß.example/")
@example("http://[127.0.0.1]/")
@example("http://x:99999/")
def test_normalize_url_refuses_or_normalizes_for_good(url: str) -> None:
    try:
        normalized = normalize_url(url)
    except TargetNotAllowed:
        return
    assert normalize_url(normalized) == normalized


@given(URLS)
def test_the_checked_host_is_the_host_of_the_normalized_url(url: str) -> None:
    try:
        normalized = normalize_url(url)
    except TargetNotAllowed:
        return
    assert checked_host(url) == checked_host(normalized)
    assert checked_host(url) == (urlsplit(normalized).hostname or "")


@given(URLS, URLS)
@example("http://site.example/", "http://%6cocalhost/")
@example("http://site.example/", "http://[127.0.0.1]/")
def test_a_redirect_target_is_refused_or_normalized(base: str, location: str) -> None:
    try:
        base = normalize_url(base)
        joined = _redirect_url(base, location)
    except TargetNotAllowed:
        return
    assert normalize_url(joined) == joined


# --- caller headers ------------------------------------------------------------------------------


@given(st.dictionaries(st.text(max_size=12), st.text(max_size=20), max_size=4))
@example({"X-A": "1\r\n\r\nGET http://10.0.0.5/ HTTP/1.1"})
@example({"X-A\n": "1"})
def test_accepted_headers_hold_no_line_breaks(headers: dict[str, str]) -> None:
    try:
        request = FetchRequest.model_validate(
            {"url": "http://site.example/", "headers": headers}
        )
    except ValidationError:
        return
    for name, value in request.headers.items():
        assert HEADER_NAME.fullmatch(name)
        assert not set(value) & {"\r", "\n", "\0"}


# --- proxy lists ---------------------------------------------------------------------------------

POOL_USER, POOL_PASSWORD = "pool-user", "pool-pw"
LIST_HOSTS = st.sampled_from(
    ["198.51.100.1", "proxy.example", "[::1]", "", "a b", "h@st", "xn--zca", "h:1"]
)
LIST_PORTS = st.sampled_from(["8080", "1", "65535", "0", "65536", "x", "", "-1"])
LINE_CREDENTIALS = st.sampled_from(["u", "p@ss", "a:b", "", "%40"])
LIST_LINES = st.one_of(
    st.builds(lambda h, p: f"{h}:{p}", LIST_HOSTS, LIST_PORTS),
    st.builds(
        lambda h, p, u, pw: f"{h}:{p}:{u}:{pw}",
        LIST_HOSTS,
        LIST_PORTS,
        LINE_CREDENTIALS,
        LINE_CREDENTIALS,
    ),
    st.builds(
        lambda s, userinfo, h, p: f"{s}://{userinfo}{h}:{p}",
        st.sampled_from(["http", "https", "socks5", "socks5h", "ftp", "file"]),
        st.sampled_from(["", "own:pw@", "token@"]),
        LIST_HOSTS,
        LIST_PORTS,
    ),
    st.sampled_from(["", "# comment", "   ", "not a proxy"]),
    st.text(max_size=30),
)


@given(st.lists(LIST_LINES, max_size=8), st.sampled_from(["http", "socks5"]))
def test_proxy_lists_yield_only_valid_proxies(lines: list[str], scheme: str) -> None:
    urls, skipped = parse_proxy_list("\n".join(lines), scheme, POOL_USER, POOL_PASSWORD)

    assert skipped >= 0
    for url in urls:
        assert check_proxy_url(url) == url


@given(st.lists(LIST_LINES, max_size=8))
@example(["http://attacker.example:3128"])
def test_pool_credentials_only_reach_host_port_lines(lines: list[str]) -> None:
    pool_userinfo = f"{quote(POOL_USER, safe='')}:{quote(POOL_PASSWORD, safe='')}@"
    bare_hosts = {
        line.split(":")[0]
        for line in lines
        if "://" not in line and len(line.split(":")) == 2
    }

    urls, _ = parse_proxy_list("\n".join(lines), "http", POOL_USER, POOL_PASSWORD)

    for url in urls:
        if pool_userinfo in url:
            assert urlsplit(url).netloc.rpartition("@")[2].rsplit(":", 1)[0] in (
                bare_hosts
            )


# --- redaction -----------------------------------------------------------------------------------

SECRET = "S3cretMarker9"
SECRET_NAMES = st.sampled_from(
    ["password", "Passwd", "client_secret", "token", "API_KEY", "api-key", "x-api-key",
     "credentials", "Authorization", "Cookie", "proxy_password"]
)  # fmt: skip
PLAIN_NAMES = st.sampled_from(["url", "proxy", "endpoint", "mirror", "name", "headers"])
SECRET_VALUES = st.sampled_from(
    [
        SECRET,
        f"Bearer {SECRET}",
        f"http://user:{SECRET}@proxy.example:8080",
        f"socks5h://{SECRET}@proxy.example:1080",
        f"http://{SECRET}:@proxy.example:8080",
        f"https://solver.example/?token={SECRET}&region=eu",
        f"https://api.example/v1?a=1&api-key={SECRET}",
    ]
)
# Under a plain name, only a value whose secret sits where a URL's secrets go is redacted.
URL_SECRETS = st.sampled_from(
    [
        f"http://user:{SECRET}@proxy.example:8080",
        f"socks5h://{SECRET}@proxy.example:1080",
        f"http://{SECRET}:@proxy.example:8080",
        f"https://solver.example/?token={SECRET}",
        f"https://api.example/?x=1&password={SECRET}",
    ]
)


def settings_tree() -> st.SearchStrategy[Any]:
    leaves = st.one_of(
        st.tuples(SECRET_NAMES, SECRET_VALUES),
        st.tuples(PLAIN_NAMES, URL_SECRETS),
        st.tuples(
            PLAIN_NAMES, st.sampled_from(["chrome", "http://solver:8191", 3, None])
        ),
    )
    return st.recursive(
        st.lists(leaves, max_size=4).map(dict),
        lambda children: st.one_of(
            st.lists(st.tuples(PLAIN_NAMES, children), max_size=3).map(dict),
            st.lists(children, max_size=3),
        ),
        max_leaves=10,
    )


@given(settings_tree())
def test_redacted_settings_never_show_a_secret(settings: Any) -> None:
    assert SECRET not in repr(redact(settings))


# --- block detection -----------------------------------------------------------------------------

MARKERS = [marker for _, marker in CHALLENGE_MARKERS]
BODY_PIECES = st.one_of(
    st.binary(max_size=40),
    st.sampled_from([m.encode() for m in MARKERS]),
    st.sampled_from([b"\xff\xfe", b"\x00", "é€".encode(), b"<html>", b"</title>"]),
)


@given(
    st.integers(100, 599),
    st.dictionaries(
        st.sampled_from(
            ["content-type", "Content-Type", "cf-mitigated", "x-amzn-waf-action"]
        ),
        st.text(max_size=30),
        max_size=3,
    ),
    st.lists(BODY_PIECES, max_size=12).map(b"".join),
)
def test_detection_never_fails(
    status: int, headers: dict[str, str], body: bytes
) -> None:
    reason = detect_block(EngineResponse("http://site.example/", status, headers, body))
    assert reason is None or isinstance(reason, str)


@given(
    st.sampled_from(MARKERS),
    st.binary(max_size=200),
    st.binary(max_size=200),
    st.sampled_from([200, 202, 404]),
)
def test_a_marker_in_an_html_page_is_always_found(
    marker: str, before: bytes, after: bytes, status: int
) -> None:
    body = before + b" " + marker.encode() + b" " + after
    response = EngineResponse(
        "http://site.example/", status, {"content-type": "text/html"}, body
    )

    assert detect_block(response) is not None


# --- cookies -------------------------------------------------------------------------------------

COOKIE_ATTRIBUTES = st.sampled_from(
    ["Path=/", "Path=", "Domain=.site.example", "Domain=", "Secure", "HttpOnly",
     "SameSite=None", "samesite=strict", "SameSite=", "Max-Age=60", "Max-Age=-1",
     "Max-Age=0", "Max-Age=99999999999999999999", "Max-Age=²", "Max-Age=x",
     "Expires=Wed, 21 Oct 2037 07:28:00 GMT", "Expires=nonsense", "Expires=",
     "Expires=Fri, 31 Dec 9999 23:59:59 GMT", "Expires=Thu, 01 Jan 1970 00:00:00 GMT"]
)  # fmt: skip
SET_COOKIES = st.one_of(
    st.builds(
        lambda name, value, attributes: "; ".join([f"{name}={value}", *attributes]),
        st.sampled_from(["a", "cf_clearance", " spaced ", "", "=", "n=x"]),
        st.text(alphabet=st.characters(exclude_characters=";"), max_size=12),
        st.lists(COOKIE_ATTRIBUTES, max_size=5),
    ),
    st.text(max_size=60),
)


@given(SET_COOKIES, st.sampled_from(["site.example", ".site.example", ""]))
@example("a=1; Max-Age=²", "site.example")
@example("a=1; Max-Age=99999999999999999999", "site.example")
def test_cookies_survive_a_round_trip(set_cookie: str, host: str) -> None:
    cookie = to_flaresolverr(set_cookie, host)
    if cookie is None:
        return
    assert to_flaresolverr(to_set_cookie(cookie), host) == cookie


# --- forward proxy parsing -----------------------------------------------------------------------

# What h11 hands the proxy: the request target's bytes, decoded as _serve does.
TARGETS = st.one_of(
    st.binary(max_size=40).map(lambda b: b.decode("ascii", errors="replace")),
    st.builds(
        lambda host, port: f"{host}:{port}",
        st.sampled_from(
            ["site.example", "[::1]", "", "[", "a:b", "@x", "site.example."]
        ),
        st.sampled_from(["443", "0", "65535", "65536", "99999", "", "x", "-1", "0443"]),
    ),
)


@given(TARGETS)
@example("site.example:0")
@example("site.example:99999")
def test_connect_targets_are_refused_or_valid(target: str) -> None:
    try:
        host, port = _parse_authority(target)
    except ProxyError as e:
        assert e.status == 400
        return
    assert host
    assert 1 <= port <= 65535


@given(
    TARGETS,
    st.sampled_from(["site.example", "::1", "site.example."]),
    st.sampled_from([443, 8443]),
)
def test_a_tunnelled_request_stays_on_its_connect_host(
    target: str, host: str, port: int
) -> None:
    url = _request_url(target, (host, port))
    try:
        normalized = normalize_url(url)
    except TargetNotAllowed:
        return
    assert urlsplit(normalized).hostname == host.lower()


@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(value=st.text(max_size=40))
@example(value="Basic " + base64.b64encode(b"anyone:" + KEY.encode()).decode())
def test_proxy_auth_lets_only_the_key_through(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KAKUREMINO_API_KEYS", KEY)
    try:
        _check_proxy_auth([("Proxy-Authorization", value)])
    except ProxyError as e:
        assert e.status == 407
        return
    assert value.partition(" ")[0].lower() == "basic"
    assert base64.b64decode(value.partition(" ")[2]).decode().partition(":")[2] == KEY
