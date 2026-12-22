import socket
import threading
import time
from typing import Any

import pytest
from curl_cffi.requests import AsyncSession, Response

from kakuremino.config import Config, Route
from kakuremino.core.detect import detect_block
from kakuremino.core.engine import EngineConfigBase, EngineError
from kakuremino.core.models import FetchRequest
from kakuremino.core.router import AllEnginesFailed, Router
from kakuremino.engines.curl_cffi_engine import CurlCffiEngine, CurlCffiEngineConfig
from kakuremino.engines.flaresolverr_engine import (
    FlareSolverrEngineConfig,
    _engine_response,
)
from tests.conftest import FIXTURES, FakeSite, Socks5Server

pytestmark = pytest.mark.anyio


def solver_config(url: str) -> FlareSolverrEngineConfig:
    return FlareSolverrEngineConfig.model_validate({"type": "flaresolverr", "url": url})


def router(**engines: EngineConfigBase) -> Router:
    return Router(
        Config(
            allow_private_targets=True,
            engines=engines,
            routes=[Route(hosts=["*"], chain=list(engines))],
        )
    )


async def test_curl_cffi_through_proxy(site: str) -> None:
    result = await router(proxied=CurlCffiEngineConfig(proxy=site)).fetch(
        FetchRequest.model_validate({"url": "http://example.invalid/page"})
    )

    assert result.response.body == b"via proxy: http://example.invalid/page"


@pytest.mark.filterwarnings("ignore:JA3 fingerprint was altered")
@pytest.mark.filterwarnings("ignore:Akamai fingerprint was altered")
async def test_curl_cffi_custom_fingerprints(
    site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    ja3 = (
        "771,49195-49199-49196-49200-52393-52392-49161-49171-49162-49172-4865-4866-4867,"
        "0-11-65281-23-18-5-10-13-16-43-51,4588-29-23-24-25,0"
    )
    akamai = "1:65536;2:0;4:6291456;6:262144|15663105|0|m,a,s,p"
    # A plain-HTTP fake site can't see a fingerprint, so check what reaches curl_cffi.
    sent: list[tuple[object, object]] = []
    real_request = AsyncSession.request

    async def request(self: AsyncSession, *args: Any, **kwargs: Any) -> Response:
        sent.append((kwargs.get("ja3"), kwargs.get("akamai")))
        return await real_request(self, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "request", request)
    config = CurlCffiEngineConfig(impersonate="firefox", ja3=ja3, akamai=akamai)
    result = await router(custom=config).fetch(
        FetchRequest.model_validate({"url": f"{site}/ok"})
    )

    assert result.response.status == 200
    assert sent == [(ja3, akamai)]


async def test_curl_cffi_gives_up_after_the_timeout() -> None:
    with socket.create_server(("127.0.0.1", 0)) as silent:
        url = f"http://127.0.0.1:{silent.getsockname()[1]}/"
        started = time.monotonic()
        with pytest.raises(AllEnginesFailed, match="(?i)timed out"):
            await router(plain=CurlCffiEngineConfig()).fetch(
                FetchRequest.model_validate({"url": url, "timeout": 0.5})
            )

    assert time.monotonic() - started < 5


async def test_curl_cffi_reports_the_user_agent_it_sent(site: str) -> None:
    request = FetchRequest.model_validate(
        {"url": f"{site}/echo-ua", "headers": {"User-Agent": "scraper/1.0"}}
    )
    own = await router(plain=CurlCffiEngineConfig()).fetch(request)
    impersonated = await router(
        browser=CurlCffiEngineConfig(impersonate="chrome")
    ).fetch(request)

    assert (own.response.body, own.response.user_agent) == (
        b"scraper/1.0",
        "scraper/1.0",
    )
    assert impersonated.response.user_agent is None  # curl_cffi chose it


@pytest.mark.parametrize(("status", "problem"), [(407, "refused"), (502, None)])
async def test_curl_cffi_connect_answers_are_classified(
    status: int, problem: str | None
) -> None:
    # 407 is the HTTP proxy refusing us; 502 is the target failing behind a working proxy.
    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(5)

        def answer() -> None:
            client, _ = listener.accept()
            with client:
                client.recv(65536)
                client.sendall(
                    f"HTTP/1.1 {status} No\r\nContent-Length: 0\r\n\r\n".encode()
                )

        thread = threading.Thread(target=answer)
        thread.start()
        engine = CurlCffiEngine(CurlCffiEngineConfig(), allow_private_targets=True)
        with pytest.raises(EngineError) as error:
            await engine.fetch(
                FetchRequest.model_validate({"url": "https://example.invalid/"}),
                proxy=f"http://127.0.0.1:{listener.getsockname()[1]}",
            )
        thread.join()

    assert error.value.proxy_problem == problem


async def test_flaresolverr_get(site: str) -> None:
    result = await router(solver=solver_config(site)).fetch(
        FetchRequest.model_validate({"url": "https://example.com/page"})
    )

    assert result.engine == "solver"
    assert result.response.status == 200
    assert result.response.url == "https://example.com/page"
    assert result.response.body == b"<html>solved request.get </html>"
    assert result.response.headers["content-type"].startswith("text/html")


async def test_flaresolverr_post(site: str) -> None:
    request = FetchRequest.model_validate(
        {"url": "https://example.com/form", "method": "POST", "body": "a=1&b=2"}
    )
    result = await router(solver=solver_config(site)).fetch(request)

    assert result.response.body == b"<html>solved request.post a=1&b=2</html>"


async def test_flaresolverr_error_falls_through(site: str) -> None:
    with pytest.raises(AllEnginesFailed, match="Error: timeout"):
        await router(solver=solver_config(site)).fetch(
            FetchRequest.model_validate({"url": "https://example.com/fs-error"})
        )


async def test_flaresolverr_rejects_other_methods(site: str) -> None:
    request = FetchRequest.model_validate(
        {"url": "https://example.com/", "method": "PUT"}
    )
    with pytest.raises(AllEnginesFailed, match="only supports GET and POST"):
        await router(solver=solver_config(site)).fetch(request)


async def test_curl_cffi_through_socks5h(site: str, socks5: Socks5Server) -> None:
    port = site.rsplit(":", 1)[1]
    config = CurlCffiEngineConfig(proxy=f"socks5h://127.0.0.1:{socks5.port}")
    result = await router(socks=config).fetch(
        FetchRequest.model_validate({"url": f"http://localhost:{port}/ok"})
    )

    assert result.response.body == b"<html>real page</html>"
    assert socks5.targets == [f"localhost:{port}"]  # the proxy resolved the name


async def test_curl_cffi_through_socks5(site: str, socks5: Socks5Server) -> None:
    port = site.rsplit(":", 1)[1]
    config = CurlCffiEngineConfig(proxy=f"socks5://127.0.0.1:{socks5.port}")
    result = await router(socks=config).fetch(
        FetchRequest.model_validate({"url": f"http://127.0.0.1:{port}/ok"})
    )

    assert result.response.body == b"<html>real page</html>"
    assert socks5.targets == [f"127.0.0.1:{port}"]  # an address, not a name


async def test_curl_cffi_socks5_credentials(
    site: str, socks5_auth: Socks5Server
) -> None:
    good = CurlCffiEngineConfig(
        proxy=f"socks5h://user:secret@127.0.0.1:{socks5_auth.port}"
    )
    result = await router(socks=good).fetch(
        FetchRequest.model_validate({"url": f"{site}/ok"})
    )

    assert result.response.status == 200


async def test_curl_cffi_socks5_wrong_password(
    site: str, socks5_auth: Socks5Server
) -> None:
    bad = CurlCffiEngineConfig(
        proxy=f"socks5h://user:wrong@127.0.0.1:{socks5_auth.port}"
    )
    with pytest.raises(AllEnginesFailed, match="rejected by the SOCKS5 server"):
        await router(socks=bad).fetch(
            FetchRequest.model_validate({"url": f"{site}/ok"})
        )


async def test_flaresolverr_proxy_is_passed_on(site: str) -> None:
    config = FlareSolverrEngineConfig.model_validate(
        {"type": "flaresolverr", "url": site, "proxy": "socks5://10.0.0.5:1080"}
    )
    FakeSite.solver_payloads.clear()
    await router(solver=config).fetch(
        FetchRequest.model_validate({"url": "https://example.com/"})
    )

    assert FakeSite.solver_payloads[-1]["proxy"] == {"url": "socks5://10.0.0.5:1080"}


@pytest.mark.parametrize(
    "proxy, error",
    [
        ("socks5://user:pass@10.0.0.5:1080", "credentials"),
        ("socks5h://10.0.0.5:1080", "http://, socks4:// or socks5://"),
        ("10.0.0.5:1080", "http://, socks4:// or socks5://"),
    ],
    ids=["credentials", "socks5h", "no-scheme"],
)
def test_flaresolverr_proxy_validation(proxy: str, error: str) -> None:
    with pytest.raises(ValueError, match=error):
        FlareSolverrEngineConfig.model_validate(
            {"type": "flaresolverr", "url": "http://flaresolverr:8191", "proxy": proxy}
        )


def solver_answer(page: str) -> dict[str, object]:
    """A solver's answer as Byparr gives it: the challenge's headers, the final page."""
    return {
        "status": "ok",
        "solution": {
            "url": "https://example.com/",
            "status": 200,
            "headers": {"cf-mitigated": "challenge", "Content-Type": "text/html"},
            "response": page,
            "cookies": [{"name": "cf_clearance", "value": "token"}],
        },
    }


def test_solver_challenge_headers_do_not_mark_a_solved_page_blocked() -> None:
    response = _engine_response(
        solver_answer("<html><title>Recipe</title></html>"),
        "https://example.com/",
        None,
    )

    assert "cf-mitigated" not in response.headers
    assert detect_block(response) is None


def test_unsolved_challenge_is_still_recognised_by_its_page() -> None:
    page = "<html><head><title>Just a moment...</title></head></html>"
    response = _engine_response(solver_answer(page), "https://example.com/", None)

    assert detect_block(response) == "Cloudflare challenge"


async def test_flaresolverr_browser_error_page_moves_on(site: str) -> None:
    # The solver answers 200 with Chrome's own error page.
    result = await router(
        solver=solver_config(site), plain=CurlCffiEngineConfig()
    ).fetch(FetchRequest.model_validate({"url": f"{site}/fs-neterror"}))

    first, second = result.attempts
    assert first.engine == "solver"
    assert (
        first.error
        == "FlareSolverr: the browser couldn't load the page (ERR_UNSAFE_PORT)"
    )
    assert second.engine == "plain" and result.engine == "plain"


def test_flaresolverr_browser_proxy_error_benches_the_proxy() -> None:
    page = (FIXTURES / "flaresolverr" / "chrome-neterror.html").read_text()
    page = page.replace("ERR_UNSAFE_PORT", "ERR_PROXY_CONNECTION_FAILED")
    data = {"status": "ok", "solution": {"url": "https://a.example/", "response": page}}

    with pytest.raises(EngineError) as error:
        _engine_response(data, "https://a.example/", "http://proxy.example:3128")
    assert error.value.proxy_problem == "unreachable"
    with pytest.raises(EngineError) as error:
        _engine_response(data, "https://a.example/", None)
    assert error.value.proxy_problem is None
