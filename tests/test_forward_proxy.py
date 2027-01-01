import base64
import ssl
import urllib.error
import urllib.request
from collections.abc import Iterator
from http.client import HTTPResponse
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kakuremino.api import create_app
from kakuremino.ca import CA_KEY_FILE, CertificateAuthority
from kakuremino.config import Config, ProxyConfig, Route
from kakuremino.engines.curl_cffi_engine import CurlCffiEngineConfig
from kakuremino.forward_proxy import ProxyError, _parse_authority, _request_url


def proxy_config(allow_private_targets: bool = True) -> Config:
    """Upstream certificates aren't verified: the fake HTTPS site's CA is a throwaway one."""
    return Config(
        allow_private_targets=allow_private_targets,
        proxy=ProxyConfig(enabled=True, host="127.0.0.1", port=0),
        engines={
            "plain": CurlCffiEngineConfig(verify=False),
            "browser": CurlCffiEngineConfig(impersonate="chrome", verify=False),
        },
        routes=[Route(hosts=["*"], chain=["plain", "browser"])],
    )


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(proxy_config())) as client:
        yield client


def opener(client: TestClient, trust_ca: bool = True) -> urllib.request.OpenerDirector:
    proxy = f"http://127.0.0.1:{client.app.state.proxy.port}"  # type: ignore[attr-defined]
    context = ssl.create_default_context()
    if trust_ca:
        context.load_verify_locations(cadata=client.get("/api/v1/ca.pem").text)
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy}),
        urllib.request.HTTPSHandler(context=context),
    )


def get(
    client: TestClient, url: str, method: str = "GET", **kwargs: object
) -> HTTPResponse | urllib.error.HTTPError:
    request = urllib.request.Request(url, method=method, **kwargs)  # type: ignore[arg-type]
    try:
        response: HTTPResponse = opener(client).open(request, timeout=10)
        return response
    except urllib.error.HTTPError as e:
        return e


def test_http_request_goes_through_engines(client: TestClient, site: str) -> None:
    response = get(client, f"{site}/protected")

    assert response.status == 200
    assert response.read() == b"<html>real page</html>"
    assert response.headers["x-kakuremino-engine"] == "browser"


def test_https_is_intercepted_with_a_trusted_certificate(
    client: TestClient, tls_site: str
) -> None:
    # The client verifies the proxy's certificate for 127.0.0.1 against the proxy's CA.
    response = get(client, f"{tls_site}/protected")

    assert response.status == 200
    assert response.read() == b"<html>real page</html>"
    assert response.headers["x-kakuremino-engine"] == "browser"


def test_https_rejected_without_trusting_the_ca(
    client: TestClient, tls_site: str
) -> None:
    with pytest.raises(urllib.error.URLError, match="CERTIFICATE_VERIFY_FAILED"):
        opener(client, trust_ca=False).open(f"{tls_site}/ok", timeout=10)


def test_binary_body_is_untouched(client: TestClient, tls_site: str) -> None:
    response = get(client, f"{tls_site}/binary")

    assert response.read() == b"\x89PNG\r\n\x1a\n\x00\xff"
    assert response.headers["content-type"] == "image/png"


def test_set_cookie_headers_stay_separate(client: TestClient, tls_site: str) -> None:
    response = get(client, f"{tls_site}/cookies")

    assert response.headers.get_all("set-cookie") == [
        "a=1; Expires=Wed, 21 Oct 2037 07:28:00 GMT; Path=/",
        "b=2; Expires=Thu, 22 Oct 2037 07:28:00 GMT; Path=/",
    ]


def test_redirects_are_passed_to_the_client(client: TestClient, site: str) -> None:
    proxy = f"http://127.0.0.1:{client.app.state.proxy.port}"  # type: ignore[attr-defined]

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args: object, **kwargs: object) -> None:
            return None

    no_redirect = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy}), NoRedirect()
    )
    with pytest.raises(urllib.error.HTTPError) as error:
        no_redirect.open(f"{site}/redirect", timeout=10)
    error.value.close()

    assert error.value.code == 302
    assert error.value.headers["location"] == "/ok"


def test_post_body_is_forwarded(client: TestClient, tls_site: str) -> None:
    response = get(
        client,
        f"{tls_site}/form",
        method="POST",
        data=b"a=1&b=2",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )

    assert response.read() == b"posted: a=1&b=2 (application/x-www-form-urlencoded)"


def test_head_request(client: TestClient, tls_site: str) -> None:
    response = get(client, f"{tls_site}/ok", method="HEAD")

    assert response.status == 200
    assert response.read() == b""


def test_private_target_refused(site: str) -> None:
    with (
        TestClient(create_app(proxy_config(allow_private_targets=False))) as client,
        get(client, f"{site}/ok") as response,
    ):
        body = response.read()

    assert response.status == 403
    assert b"non-public address" in body


def test_not_a_proxy_request(client: TestClient) -> None:
    port = client.app.state.proxy.port  # type: ignore[attr-defined]
    with pytest.raises(urllib.error.HTTPError) as error:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10)
    error.value.close()

    assert error.value.code == 400


def test_proxy_auth_with_api_key(
    client: TestClient, site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KAKUREMINO_API_KEYS", "secret")

    def status(credentials: bytes, separator: str = " ") -> int | None:
        value = f"Basic{separator}{base64.b64encode(credentials).decode()}"
        with get(client, f"{site}/ok", headers={"Proxy-Authorization": value}) as r:
            return r.status

    with get(client, f"{site}/ok") as refused:
        assert refused.status == 407
        assert refused.headers["proxy-authenticate"] == 'Basic realm="kakuremino"'
    assert status(b"user:nope") == 407
    # The user name ends at the first colon (RFC 7617): this password is "x:secret".
    assert status(b"user:x:secret") == 407
    assert status(b"anyone:secret") == 200
    # RFC 7235 allows more than one space after the scheme.
    assert status(b"anyone:secret", separator="  ") == 200


@pytest.mark.parametrize(
    "target, expected",
    [
        ("example.com:443", ("example.com", 443)),
        ("[::1]:8443", ("::1", 8443)),
        # Only brackets are stripped, the case left to the engine; 1 is the lowest port.
        ("MAIL.BOX:1", ("MAIL.BOX", 1)),
        ("example.com:65535", ("example.com", 65535)),
    ],
)
def test_connect_target(target: str, expected: tuple[str, int]) -> None:
    assert _parse_authority(target) == expected


@pytest.mark.parametrize(
    "target", ["example.com", ":443", "example.com:0", "example.com:65536"]
)
def test_invalid_connect_targets(target: str) -> None:
    with pytest.raises(ProxyError) as error:
        _parse_authority(target)

    assert error.value.status == 400


@pytest.mark.parametrize(
    "target, origin, expected",
    [
        ("/p?q", ("example.com", 443), "https://example.com/p?q"),
        ("/p", ("example.com", 8443), "https://example.com:8443/p"),
        ("/p", ("::1", 444), "https://[::1]:444/p"),
    ],
)
def test_url_inside_a_tunnel(
    target: str, origin: tuple[str, int], expected: str
) -> None:
    assert _request_url(target, origin) == expected


def test_ca_endpoint_disabled_without_proxy() -> None:
    with TestClient(create_app(Config())) as client:
        assert client.get("/api/v1/ca.pem").status_code == 404


def test_ca_is_persisted(tmp_path: Path) -> None:
    first = CertificateAuthority.load_or_create(tmp_path / "ca")
    second = CertificateAuthority.load_or_create(tmp_path / "ca")

    assert first.cert_pem == second.cert_pem
    assert (tmp_path / "ca" / CA_KEY_FILE).stat().st_mode & 0o777 == 0o600


def test_ca_key_replaces_a_file_left_behind(tmp_path: Path) -> None:
    # A key file without its certificate (or a symlink at its name): the new key goes to a new file
    # that only the owner can read, never into the old file or through the link.
    directory = tmp_path / "ca"
    directory.mkdir()
    elsewhere = tmp_path / "elsewhere.pem"
    elsewhere.write_text("someone else's file")
    elsewhere.chmod(0o644)
    (directory / CA_KEY_FILE).symlink_to(elsewhere)

    CertificateAuthority.load_or_create(directory)

    key_file = directory / CA_KEY_FILE
    assert not key_file.is_symlink()
    assert key_file.stat().st_mode & 0o777 == 0o600
    assert elsewhere.read_text() == "someone else's file"


def test_clients_need_tls_1_2_or_later() -> None:
    context = CertificateAuthority.load_or_create(None).context_for("example.com")

    assert context.minimum_version == ssl.TLSVersion.TLSv1_2
