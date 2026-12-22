import json
import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import PlainTextResponse
from pydantic import HttpUrl

from kakuremino import __version__
from kakuremino.auth import check_keys, require_api_key
from kakuremino.ca import CertificateAuthority
from kakuremino.config import Config, load_config
from kakuremino.core.models import FetchRequest, FetchResult
from kakuremino.core.router import AllEnginesFailed, NoRoute, Router, UnknownEngine
from kakuremino.core.safety import TargetNotAllowed, TargetUnresolvable
from kakuremino.flaresolverr_api import create_flaresolverr_router
from kakuremino.forward_proxy import ForwardProxy
from kakuremino.log import configure_logging, fields, trace_id
from kakuremino.probe import run_probe
from kakuremino.schemas import (
    EnginesHealthResponse,
    EnginesResponse,
    FetchResponse,
    HealthResponse,
    HostsResponse,
    PoolStatus,
    ProbeRequest,
    ProbeResponse,
    ProxiesResponse,
    attempt_response,
    engines_health_response,
    engines_response,
    fetch_response,
    hosts_response,
)

API_PREFIX = "/api/v1"
APP_VERSION = __version__

access_logger = logging.getLogger("kakuremino.access")


def app_factory() -> FastAPI:
    """`kakuremino serve`'s factory; logging is set up here, not in create_app, for pytest's log
    capture."""
    configure_logging()
    return create_app()


def create_app(config: Config | None = None) -> FastAPI:
    check_keys()
    config = config or load_config()
    router = Router(config)
    proxy: ForwardProxy | None = None
    if config.proxy.enabled:
        proxy = ForwardProxy(
            router,
            CertificateAuthority.load_or_create(config.proxy.ca_dir),
            max_body_bytes=config.limits.request_body_mb * 1024 * 1024,
            max_connections=config.limits.proxy_connections,
            max_per_client=config.limits.proxy_connections_per_client,
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Inside the try, so the refresh tasks are stopped even if the proxy can't start.
        try:
            router.start_refreshing()
            if proxy is not None:
                await proxy.start(config.proxy.host, config.proxy.port)
            yield
        finally:
            if proxy is not None:
                await proxy.stop()
            await router.stop_refreshing()

    app = FastAPI(
        title="Kakuremino",
        version=APP_VERSION,
        docs_url=f"{API_PREFIX}/docs",
        redoc_url=None,
        openapi_url=f"{API_PREFIX}/openapi.json",
        lifespan=lifespan,
        max_body_size=config.limits.request_body_mb * 1024 * 1024,
    )
    app.state.proxy = proxy

    @app.middleware("http")
    async def log_request(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = uuid.uuid4().hex
        token = trace_id.set(request_id)
        started = time.monotonic()
        try:
            response = await call_next(request)
        finally:
            trace_id.reset(token)
        response.headers["X-Request-Id"] = request_id
        # The route template, not the raw path: the FlareSolverr path holds the API key. An
        # unmatched path (a trailing slash, /v2) can still hold it: masked.
        route = request.scope.get("route")
        path = getattr(route, "path", None) or _masked_path(request.url.path)
        access_logger.info(
            f"{request.method} {path} {response.status_code}",
            extra=fields(
                trace_id=request_id,
                method=request.method,
                path=path,
                status=response.status_code,
                duration_ms=round((time.monotonic() - started) * 1000),
                client=request.client.host if request.client else None,
            ),
        )
        return response

    api = APIRouter(prefix=API_PREFIX)

    @api.get("/health")
    def health() -> HealthResponse:
        return HealthResponse(status="ok", version=APP_VERSION)

    @api.get(
        "/ca.pem",
        response_class=Response,
        responses={
            200: {"description": "The forward proxy's CA certificate (PEM)."},
            404: {"description": "The forward proxy is disabled."},
        },
    )
    def ca_certificate() -> Response:
        """The certificate clients must trust to verify HTTPS through the forward proxy."""
        if proxy is None:
            raise HTTPException(
                status_code=404, detail="The forward proxy is disabled."
            )
        return Response(
            content=proxy.ca.cert_pem,
            media_type="application/x-pem-file",
            headers={"Content-Disposition": 'attachment; filename="kakuremino-ca.pem"'},
        )

    @api.post("/fetch", dependencies=[Depends(require_api_key)])
    async def fetch(request: FetchRequest) -> FetchResponse:
        """Fetch a URL and return the response as JSON, with every engine attempt."""
        return fetch_response(await _fetch(router, request))

    @api.get(
        "/fetch",
        dependencies=[Depends(require_api_key)],
        response_class=Response,
        responses={200: {"description": "The target's body, status and content type."}},
    )
    async def fetch_raw(
        request: Request,
        url: Annotated[
            HttpUrl,
            Query(
                description="URL to fetch, percent-encoded (it may contain ?, &, # or +)."
            ),
        ],
        engine: Annotated[
            list[str] | None,
            Query(
                description="Engines to try, in this order, instead of the matching route "
                "(repeatable)."
            ),
        ] = None,
    ) -> Response:
        """Fetch a URL with GET and return the target's response as-is."""
        result = await _fetch(router, FetchRequest(url=url, engines=engine or None))
        response = result.response
        headers = {
            # The target's page is served on Kakuremino's origin: a browser that opens it must not
            # run its scripts there (they could call this API), or guess another content type.
            "Content-Security-Policy": "sandbox",
            "X-Content-Type-Options": "nosniff",
            "X-Kakuremino-Engine": result.engine,
            "X-Kakuremino-Attempts": ", ".join(
                f"{a.engine}={a.status or 'error'}" for a in result.attempts
            ),
        }
        return Response(
            content=response.body,
            status_code=response.status,
            media_type=response.headers.get("content-type"),
            headers=headers,
        )

    app.include_router(api)
    app.include_router(_probe_route(router))
    app.include_router(_status_routes(config, router))
    app.include_router(create_flaresolverr_router(router, APP_VERSION))
    return app


def _probe_route(router: Router) -> APIRouter:
    api = APIRouter(prefix=API_PREFIX, dependencies=[Depends(require_api_key)])

    @api.post("/probe")
    async def probe(request: ProbeRequest) -> ProbeResponse:
        """Try each engine on its own on a URL, plus a few fingerprints the config doesn't have,
        and suggest a route for the host.

        Sends one request per engine; browser engines only when nothing else got through
        (unless `all`), so it can take a minute or two."""
        try:
            return await run_probe(router, request)
        except TargetNotAllowed as e:
            raise HTTPException(status_code=403, detail=str(e)) from e
        except TargetUnresolvable as e:
            raise HTTPException(status_code=502, detail=str(e)) from e

    return api


def _status_routes(config: Config, router: Router) -> APIRouter:
    api = APIRouter(prefix=API_PREFIX, dependencies=[Depends(require_api_key)])

    @api.get("/engines")
    async def engines() -> EnginesResponse:
        """The configured engines, routes (in the order they're matched) and proxy pools."""
        return engines_response(config, router)

    @api.get("/engines/health")
    async def engines_health() -> EnginesHealthResponse:
        """Each engine's own health check, such as whether a solver answers; null when it has none.

        Not part of `/health`: Kakuremino works while a solver is down."""
        return engines_health_response(await router.check_health())

    @api.get("/hosts")
    async def hosts() -> HostsResponse:
        """Engines remembered per route and host, and solved challenges kept for reuse (no cookie values)."""
        return hosts_response(router)

    @api.get(
        "/metrics",
        response_class=PlainTextResponse,
        responses={200: {"description": "Prometheus's text format, version 0.0.4."}},
    )
    async def metrics() -> PlainTextResponse:
        """Counters and timings per engine since the start, for Prometheus to scrape."""
        return PlainTextResponse(
            router.metrics_text(APP_VERSION),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    @api.get("/proxies")
    async def proxies() -> ProxiesResponse:
        """Every proxy pool's health: which proxies are benched, and why."""
        return ProxiesResponse(
            pools={
                name: PoolStatus.model_validate(pool.status())
                for name, pool in router.pools.items()
            }
        )

    return api


async def _fetch(router: Router, request: FetchRequest) -> FetchResult:
    try:
        return await router.fetch(request)
    except TargetNotAllowed as e:
        raise HTTPException(status_code=403, detail=str(e)) from e
    except NoRoute as e:
        raise HTTPException(status_code=403, detail=str(e)) from e
    except UnknownEngine as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except TargetUnresolvable as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    except AllEnginesFailed as e:
        raise HTTPException(
            status_code=502,
            detail={
                "error": "every engine failed",
                "attempts": [attempt_response(a).model_dump() for a in e.attempts],
            },
        ) from e


def openapi_json() -> str:
    """The OpenAPI document as committed in docs/openapi.json (`task openapi` regenerates it)."""
    return (
        json.dumps(create_app(Config()).openapi(), indent=2, ensure_ascii=False) + "\n"
    )


def _masked_path(path: str) -> str:
    prefix, _, rest = path.partition("/flaresolverr/")
    if prefix or not rest:
        return path
    _, slash, tail = rest.partition("/")
    return f"/flaresolverr/***{slash}{tail}"
