import json
import socket
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, ClassVar, cast

import pytest
import uvicorn
from curl_cffi.requests import Response

from kakuremino.api import create_app
from kakuremino.auth import API_KEYS_ENV_VAR
from kakuremino.config import Config, Route
from kakuremino.core.engine import EngineError
from kakuremino.core.models import FetchRequest
from kakuremino.core.router import AllEnginesFailed, Router
from kakuremino.core.safety import TargetNotAllowed
from kakuremino.engines.curl_cffi_engine import CurlCffiEngineConfig
from kakuremino.engines.kakuremino_engine import (
    KakureminoEngine,
    KakureminoEngineConfig,
    _engine_response,
    _problem,
)
from kakuremino.schemas import redact

pytestmark = pytest.mark.anyio

KEY = "remote-key-remote-key-remote-key"


@pytest.fixture
def remote(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Another Kakuremino with an API key and a chain of its own: plain curl, then Chrome."""
    monkeypatch.setenv(API_KEYS_ENV_VAR, KEY)
    app = create_app(
        Config(
            allow_private_targets=True,
            engines={
                "plain": CurlCffiEngineConfig(),
                "chrome": CurlCffiEngineConfig(impersonate="chrome"),
            },
            routes=[Route(hosts=["*"], chain=["plain", "chrome"])],
        )
    )
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "the remote Kakuremino didn't start"
        time.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


def engine_config(url: str, api_key: str | None = KEY) -> KakureminoEngineConfig:
    return KakureminoEngineConfig.model_validate(
        {"type": "kakuremino", "url": url, "api_key": api_key}
    )


def via_remote(url: str, api_key: str | None = KEY) -> Router:
    return Router(
        Config(
            allow_private_targets=True,
            engines={"remote": engine_config(url, api_key)},
            routes=[Route(hosts=["*"], chain=["remote"])],
        )
    )


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def fetch(router: Router, url: str, **fields: object) -> tuple[int, bytes]:
    result = await router.fetch(FetchRequest.model_validate({"url": url, **fields}))
    return result.response.status, result.response.body


async def test_a_page_comes_through_the_other_kakuremino(
    remote: str, site: str
) -> None:
    result = await via_remote(remote).fetch(
        FetchRequest.model_validate({"url": f"{site}/ok"})
    )

    assert (result.response.status, result.response.body) == (
        200,
        b"<html>real page</html>",
    )
    assert result.engine == "remote"


async def test_the_other_kakuremino_runs_its_own_chain(remote: str, site: str) -> None:
    # Its plain curl is blocked; its Chrome engine gets through, as one attempt here.
    result = await via_remote(remote).fetch(
        FetchRequest.model_validate({"url": f"{site}/protected"})
    )

    assert result.response.body == b"<html>real page</html>"
    assert [a.engine for a in result.attempts] == ["remote"]


async def test_the_url_after_redirects_comes_back(remote: str, site: str) -> None:
    result = await via_remote(remote).fetch(
        FetchRequest.model_validate({"url": f"{site}/redirect"})
    )

    assert result.response.url == f"{site}/ok"


async def test_binary_content_arrives_intact(remote: str, site: str) -> None:
    result = await via_remote(remote).fetch(
        FetchRequest.model_validate({"url": f"{site}/binary"})
    )

    assert result.response.body == b"\x89PNG\r\n\x1a\n\x00\xff"
    assert result.response.headers["content-type"] == "image/png"


async def test_cookies_arrive_one_by_one(remote: str, site: str) -> None:
    result = await via_remote(remote).fetch(
        FetchRequest.model_validate({"url": f"{site}/cookies"})
    )

    assert result.response.cookies == [
        "a=1; Expires=Wed, 21 Oct 2037 07:28:00 GMT; Path=/",
        "b=2; Expires=Thu, 22 Oct 2037 07:28:00 GMT; Path=/",
    ]


async def test_method_body_and_redirect_setting_are_passed_on(
    remote: str, site: str
) -> None:
    router = via_remote(remote)

    assert await fetch(router, f"{site}/method", method="POST", body="a=1") == (
        200,
        b"POST a=1",
    )
    status, _ = await fetch(router, f"{site}/redirect", follow_redirects=False)
    assert status == 302


async def test_a_refused_key_is_an_engine_error(remote: str, site: str) -> None:
    with pytest.raises(AllEnginesFailed) as failed:
        await via_remote(remote, api_key="wrong-key-wrong-key-wrong-key-wrong").fetch(
            FetchRequest.model_validate({"url": f"{site}/ok"})
        )

    error = failed.value.attempts[0].error or ""
    assert "HTTP 401" in error
    assert "wrong-key" not in error


async def test_an_unreachable_kakuremino_is_an_engine_error(site: str) -> None:
    url = f"http://127.0.0.1:{closed_port()}"
    with pytest.raises(AllEnginesFailed) as failed:
        await via_remote(url).fetch(FetchRequest.model_validate({"url": f"{site}/ok"}))

    assert (failed.value.attempts[0].error or "").startswith(f"Kakuremino at {url}")


async def test_the_other_kakuremino_failing_says_why(remote: str) -> None:
    unreachable = f"http://127.0.0.1:{closed_port()}/page"
    with pytest.raises(AllEnginesFailed) as failed:
        await via_remote(remote).fetch(
            FetchRequest.model_validate({"url": unreachable})
        )

    error = failed.value.attempts[0].error or ""
    assert "HTTP 502: every engine failed (plain:" in error
    assert "; chrome:" in error


async def test_the_target_is_checked_before_asking_the_other_kakuremino() -> None:
    # The address of the other Kakuremino is never contacted: there is nothing at it.
    engine = KakureminoEngine(
        engine_config(f"http://127.0.0.1:{closed_port()}"),
        allow_private_targets=False,
    )

    with pytest.raises(TargetNotAllowed):
        await engine.fetch(FetchRequest.model_validate({"url": "http://127.0.0.1/"}))


async def test_a_binary_request_body_is_refused() -> None:
    engine = KakureminoEngine(engine_config("http://127.0.0.1:9"), True)
    request = FetchRequest.model_validate(
        {"url": "http://127.0.0.1/", "method": "POST", "body": b"\xff\xfe"}
    )

    with pytest.raises(EngineError, match="only pass on UTF-8 request bodies"):
        await engine.fetch(request)


async def test_health_checks_reachability_and_the_key(remote: str) -> None:
    assert await KakureminoEngine(engine_config(remote), True).health() is None
    refused = KakureminoEngine(engine_config(remote, "x" * 32), True)
    assert await refused.health() == f"{remote}/api/v1/engines: HTTP 401"
    gone = KakureminoEngine(engine_config(f"http://127.0.0.1:{closed_port()}"), True)
    assert (await gone.health() or "").startswith("http://127.0.0.1:")


def test_the_key_is_hidden_in_shown_settings() -> None:
    settings = redact(engine_config("https://kakuremino.example.com").model_dump())

    assert settings["api_key"] == "***"


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        ({"body_encoding": "gzip", "body": "", "headers": {}}, "body_encoding"),
        # Valid once the "!" is skipped: only strict decoding refuses it.
        ({"body_encoding": "base64", "body": "YWJj!", "headers": {}}, "base64"),
        ({"body_encoding": "text", "body": "x", "headers": []}, "items"),
    ],
)
def test_an_unexpected_answer_is_refused(
    answer: dict[str, object], problem: str
) -> None:
    with pytest.raises((ValueError, AttributeError), match=problem):
        _engine_response({"status": 200, "url": "https://example.com/", **answer})


def test_an_answer_from_before_1_1_0_has_no_cookies() -> None:
    # Older versions only join the cookies in `headers`; framing headers are dropped either way.
    response = _engine_response(
        {
            "status": 200,
            "url": "https://example.com/",
            "headers": {"Set-Cookie": "a=1", "Content-Length": "9"},
            "body": "real page",
            "body_encoding": "text",
        }
    )

    assert response.cookies == []
    assert response.headers == {"set-cookie": "a=1"}


class StandIn(BaseHTTPRequestHandler):
    """A stand-in for the other Kakuremino: keeps what it gets, answers with `answer`."""

    received: ClassVar[list[dict[str, Any]]] = []
    answer: ClassVar[bytes] = b""

    def do_POST(self) -> None:
        StandIn.received.append(
            {
                "authorization": self.headers.get("Authorization"),
                "json": json.loads(
                    self.rfile.read(int(self.headers["Content-Length"]))
                ),
            }
        )
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(StandIn.answer)))
        self.end_headers()
        try:
            self.wfile.write(StandIn.answer)
        except (BrokenPipeError, ConnectionResetError):
            pass  # The engine stops reading an answer over its size limit.

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def stand_in() -> Iterator[str]:
    StandIn.received = []
    StandIn.answer = b"<html>another service</html>"
    server = ThreadingHTTPServer(("127.0.0.1", 0), StandIn)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def answer_of_size(size: int) -> bytes:
    """A valid answer of exactly `size` bytes."""
    shell = json.dumps(
        {
            "url": "https://example.com/",
            "status": 200,
            "headers": {},
            "body": "",
            "body_encoding": "text",
        }
    ).encode()
    return shell.replace(
        b'"body": ""', b'"body": "' + b"x" * (size - len(shell)) + b'"'
    )


async def test_an_answer_of_another_kind_is_an_engine_error(
    stand_in: str, site: str
) -> None:
    engine = KakureminoEngine(engine_config(stand_in), True)

    with pytest.raises(EngineError, match="unexpected answer"):
        await engine.fetch(FetchRequest.model_validate({"url": f"{site}/ok"}))


class ErrorPage:
    status_code = 504

    def json(self) -> object:
        raise ValueError("not JSON")


def test_an_error_page_that_isnt_json_gives_its_status() -> None:
    assert _problem(cast(Response, ErrorPage())) == "HTTP 504"


def test_without_a_key_no_authorization_is_sent() -> None:
    engine = KakureminoEngine(engine_config("http://127.0.0.1:9", api_key=None), True)

    assert engine._auth() == {}


async def test_the_request_is_passed_on_whole(stand_in: str) -> None:
    StandIn.answer = answer_of_size(200)
    engine = KakureminoEngine(engine_config(stand_in), True)

    await engine.fetch(
        FetchRequest.model_validate(
            {
                "url": "https://example.com/form",
                "method": "POST",
                "headers": {"X-Custom": "1"},
                "body": "a=1",
                "timeout": 12,
                "follow_redirects": False,
            }
        )
    )

    assert StandIn.received == [
        {
            "authorization": f"Bearer {KEY}",
            "json": {
                "url": "https://example.com/form",
                "method": "POST",
                "headers": {"X-Custom": "1"},
                "body": "a=1",
                "timeout": 12,
                "follow_redirects": False,
            },
        }
    ]


@pytest.mark.parametrize(("extra", "fits"), [(0, True), (1, False)])
async def test_answers_are_capped_by_the_response_size(
    stand_in: str, extra: int, fits: bool
) -> None:
    # 1 MB of body takes 4/3 MB as base64, plus 1 MB for the rest of the answer.
    limit = int(1024 * 1024 * 4 / 3) + 1024 * 1024
    StandIn.answer = answer_of_size(limit + extra)
    config = engine_config(stand_in).model_copy(update={"max_response_mb": 1})
    request = FetchRequest.model_validate({"url": "https://example.com/"})

    if fits:
        assert (await KakureminoEngine(config, True).fetch(request)).status == 200
    else:
        with pytest.raises(EngineError):
            await KakureminoEngine(config, True).fetch(request)


@pytest.fixture
def silent_remote() -> Iterator[str]:
    """Accepts connections and never answers."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"


async def test_a_remote_that_never_answers_times_out(silent_remote: str) -> None:
    config = engine_config(silent_remote).model_copy(update={"timeout": 0.5})

    with pytest.raises(EngineError, match="Kakuremino at"):
        await KakureminoEngine(config, True).fetch(
            FetchRequest.model_validate({"url": "https://example.com/"})
        )
