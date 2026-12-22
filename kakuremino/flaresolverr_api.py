"""FlareSolverr-compatible API, so apps that support FlareSolverr (Mealie, Prowlarr, …) can use Kakuremino.

Apps append `/v1` to the configured base URL, so the base URL is `http://<host>:8000/flaresolverr`,
or `http://<host>:8000/flaresolverr/<api-key>` when API keys are configured (FlareSolverr clients can't
send an Authorization header).
"""

import time
import uuid
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, ValidationError

from kakuremino.auth import is_valid_key, keys_configured
from kakuremino.core.cookies import to_flaresolverr
from kakuremino.core.models import FetchRequest
from kakuremino.core.router import AllEnginesFailed, NoRoute, Router
from kakuremino.core.safety import TargetNotAllowed, TargetUnresolvable

MAX_TIMEOUT_SECONDS = 300


class FlareSolverrRequest(BaseModel):
    # Clients send more fields (session, cookies, proxy, …); they don't apply here.
    model_config = ConfigDict(extra="ignore")

    cmd: str
    url: str | None = None
    maxTimeout: int = 60000
    postData: str | None = None


def create_flaresolverr_router(router: Router, version: str) -> APIRouter:
    api = APIRouter(prefix="/flaresolverr", tags=["FlareSolverr-compatible"])

    async def handle(raw: Request) -> JSONResponse:
        started = _now_ms()

        def reply(status_code: int, **fields: Any) -> JSONResponse:
            body = {
                "status": "ok" if status_code == 200 else "error",
                "message": "",
                **fields,
                "startTimestamp": started,
                "endTimestamp": _now_ms(),
                "version": version,
            }
            return JSONResponse(body, status_code=status_code)

        # Validated here rather than by FastAPI: FlareSolverr answers an invalid request with 500 and
        # its error shape, never with FastAPI's 422.
        try:
            request = FlareSolverrRequest.model_validate_json(await raw.body())
        except ValidationError as e:
            return reply(500, message=f"Error: {_request_error(e)}")

        match request.cmd:
            case "request.get" | "request.post":
                pass
            case "sessions.create":
                # Kakuremino keeps no browser sessions; accept the calls so clients carry on.
                return reply(
                    200, message="Session created successfully.", session=_session_id()
                )
            case "sessions.list":
                return reply(200, sessions=[])
            case "sessions.destroy":
                return reply(200, message="The session has been removed.")
            case _:
                return reply(
                    500,
                    message=f"Error: Request parameter 'cmd' = '{request.cmd}' is invalid.",
                )

        try:
            fetch_request = _fetch_request(request)
        except ValidationError as e:
            return reply(500, message=f"Error: {e.errors()[0]['msg']}")

        try:
            result = await router.fetch(fetch_request)
        except (TargetNotAllowed, NoRoute, TargetUnresolvable, AllEnginesFailed) as e:
            return reply(500, message=f"Error: {e}")

        if result.blocked:
            return reply(500, message=f"Error solving the challenge: {result.blocked}")

        response = result.response
        solved = len(result.attempts) > 1
        return reply(
            200,
            message="Challenge solved!" if solved else "Challenge not detected!",
            solution={
                "url": response.url,
                "status": response.status,
                "headers": response.headers,
                "response": response.body.decode("utf-8", errors="replace"),
                "cookies": [
                    cookie
                    for line in response.cookies
                    if (
                        cookie := to_flaresolverr(
                            line, urlsplit(response.url).hostname or ""
                        )
                    )
                ],
                "userAgent": response.user_agent or "",
                "turnstile_token": None,
            },
        )

    @api.post("/v1", openapi_extra=REQUEST_BODY_DOC)
    async def flaresolverr(request: Request) -> JSONResponse:
        if keys_configured():
            return JSONResponse(
                {
                    "status": "error",
                    "message": "API keys are configured: use /flaresolverr/<api-key>/v1.",
                },
                status_code=401,
            )
        return await handle(request)

    @api.post("/{api_key}/v1", openapi_extra=REQUEST_BODY_DOC)
    async def flaresolverr_with_key(api_key: str, request: Request) -> JSONResponse:
        # The key first: a caller without a valid key learns nothing about the body.
        if not is_valid_key(api_key):
            return JSONResponse(
                {"status": "error", "message": "Invalid API key."}, status_code=401
            )
        return await handle(request)

    return api


# The endpoints read the body themselves (see `handle`); this keeps it documented in the OpenAPI schema.
REQUEST_BODY_DOC: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {"schema": FlareSolverrRequest.model_json_schema()}
        },
    }
}


def _request_error(error: ValidationError) -> str:
    """Worded like FlareSolverr's own errors."""
    first = error.errors(include_input=False)[0]
    field = ".".join(str(part) for part in first["loc"])
    if first["type"] == "json_invalid":
        return "The request body is not valid JSON."
    if first["type"] == "missing":
        return f"Request parameter '{field}' is mandatory."
    if not field:
        return f"Invalid request: {first['msg']}."
    return f"Request parameter '{field}' is invalid: {first['msg']}."


def _fetch_request(request: FlareSolverrRequest) -> FetchRequest:
    timeout = min(max(request.maxTimeout, 1000) / 1000, MAX_TIMEOUT_SECONDS)
    if request.cmd == "request.post":
        return FetchRequest.model_validate(
            {
                "url": request.url,
                "method": "POST",
                "body": request.postData or "",
                "headers": {"Content-Type": "application/x-www-form-urlencoded"},
                "timeout": timeout,
            }
        )
    return FetchRequest.model_validate({"url": request.url, "timeout": timeout})


def _now_ms() -> int:
    return int(time.time() * 1000)


def _session_id() -> str:
    return str(uuid.uuid4())
