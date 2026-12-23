"""Engine that hands requests to another Kakuremino over its API, so they leave from that one's address."""

import base64
import binascii
from typing import Any, Literal

from curl_cffi import CurlOpt
from curl_cffi.requests import AsyncSession, Response
from curl_cffi.requests.exceptions import RequestException
from pydantic import Field, HttpUrl

from kakuremino.core.engine import EngineConfigBase, EngineError
from kakuremino.core.models import EngineResponse, FetchRequest
from kakuremino.core.safety import check_target
from kakuremino.log import safe_url

HEALTH_TIMEOUT = 15
# The answer is JSON: the body in base64 (4 bytes for every 3), plus headers and attempts.
BASE64_GROWTH = 4 / 3
JSON_MARGIN_BYTES = 1024 * 1024
# A remote of another version may still send these; the body arrives decoded and whole.
DROPPED_HEADERS = {"content-encoding", "content-length", "transfer-encoding"}
MAX_PROBLEM_LENGTH = 300


class KakureminoEngineConfig(EngineConfigBase):
    type: Literal["kakuremino"]
    url: HttpUrl = Field(
        description="Base URL of the other Kakuremino, e.g. https://kakuremino.example.com."
    )
    api_key: str | None = Field(
        default=None,
        description="One of the other Kakuremino's API keys; use an https:// URL, or it's sent readable.",
    )
    timeout: float = Field(
        default=120,
        gt=0,
        le=600,
        description="Seconds the other Kakuremino may take per request, its whole chain included.",
    )


class KakureminoEngine:
    def __init__(self, config: KakureminoEngineConfig, allow_private_targets: bool):
        self.config = config
        self.allow_private_targets = allow_private_targets

    async def fetch(self, request: FetchRequest) -> EngineResponse:
        url = str(request.url)
        # The other Kakuremino follows redirects and checks every hop itself; here only the first URL.
        await check_target(url, self.allow_private_targets)
        payload = {
            "url": url,
            "method": request.method,
            "headers": request.headers,
            "body": _text_body(request.body),
            "timeout": request.timeout,
            "follow_redirects": request.follow_redirects,
        }
        endpoint = self._endpoint("/api/v1/fetch")
        try:
            async with AsyncSession() as session:
                session.curl_options[CurlOpt.MAXFILESIZE_LARGE] = (
                    int(self.config.max_response_mb * 1024 * 1024 * BASE64_GROWTH)
                    + JSON_MARGIN_BYTES
                )
                response = await session.post(
                    endpoint,
                    json=payload,
                    headers=self._auth(),
                    timeout=self.config.timeout,
                )
        except RequestException as e:
            raise EngineError(f"Kakuremino at {safe_url(endpoint)}: {e}") from e
        if response.status_code != 200:
            raise EngineError(
                f"Kakuremino at {safe_url(endpoint)}: {_problem(response)}"
            )
        try:
            return _engine_response(response.json())
        except (AttributeError, KeyError, TypeError, ValueError) as e:
            raise EngineError(
                f"Kakuremino at {safe_url(endpoint)}: unexpected answer ({e!r})"
            ) from e

    async def health(self) -> str | None:
        """None when the other Kakuremino answers and accepts the key, otherwise the problem."""
        endpoint = self._endpoint("/api/v1/engines")
        try:
            async with AsyncSession() as session:
                response = await session.get(
                    endpoint, headers=self._auth(), timeout=HEALTH_TIMEOUT
                )
        except RequestException as e:
            return f"{safe_url(endpoint)}: {e}"
        if not 200 <= response.status_code < 300:
            return f"{safe_url(endpoint)}: HTTP {response.status_code}"
        return None

    def _endpoint(self, path: str) -> str:
        return str(self.config.url).rstrip("/") + path

    def _auth(self) -> dict[str, str]:
        if self.config.api_key is None:
            return {}
        return {"Authorization": f"Bearer {self.config.api_key}"}


def _text_body(body: str | bytes | None) -> str | None:
    if not isinstance(body, bytes):
        return body
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError as e:
        # The API takes the request body as a JSON string.
        raise EngineError(
            "the kakuremino engine can only pass on UTF-8 request bodies"
        ) from e


def _problem(response: Response) -> str:
    """The other Kakuremino's reason for not answering, from its error body when it has one."""
    try:
        detail = response.json().get("detail")
    except (AttributeError, ValueError):
        detail = None
    if isinstance(detail, dict) and detail.get("attempts"):
        failures = "; ".join(
            f"{a.get('engine')}: {a.get('error') or a.get('status')}"
            for a in detail["attempts"]
        )
        detail = f"{detail.get('error')} ({failures})"
    text = f"HTTP {response.status_code}" + (f": {detail}" if detail else "")
    return text[:MAX_PROBLEM_LENGTH]


def _engine_response(data: Any) -> EngineResponse:
    encoding = data["body_encoding"]
    if encoding == "base64":
        try:
            body = base64.b64decode(data["body"], validate=True)
        except binascii.Error as e:
            raise ValueError(f"body isn't base64: {e}") from e
    elif encoding == "text":
        body = data["body"].encode("utf-8")
    else:
        raise ValueError(f"unknown body_encoding {encoding!r}")
    headers = {
        str(name).lower(): str(value)
        for name, value in data["headers"].items()
        if str(name).lower() not in DROPPED_HEADERS
    }
    return EngineResponse(
        url=data["url"],
        status=int(data["status"]),
        headers=headers,
        body=body,
        # Remotes before 1.1.0 send the cookies only joined in `headers`, where they can't be split.
        cookies=[str(cookie) for cookie in data.get("cookies") or []],
    )
