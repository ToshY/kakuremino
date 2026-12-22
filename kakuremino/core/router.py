import asyncio
import logging
import random
import time
from dataclasses import asdict
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Protocol, assert_never, cast
from urllib.parse import urlsplit

from kakuremino.config import (
    Config,
    DnsSource,
    ListSource,
    NordVpnSource,
    ProxyPoolConfig,
    UrlsSource,
)
from kakuremino.core.clearance import Clearance, ClearanceStore
from kakuremino.core.concurrency import HostLocks, Slots, WaitedTooLong
from kakuremino.core.detect import detect_block
from kakuremino.core.engine import Engine, EngineError, RetryOn
from kakuremino.core.engine_memory import EngineMemory, RouteHost
from kakuremino.core.metrics import Metrics, Samples
from kakuremino.core.models import (
    Attempt,
    EngineResponse,
    FetchRequest,
    FetchResult,
    HealthCheck,
)
from kakuremino.core.proxy_pool import (
    DnsProxySource,
    ListProxySource,
    NordVpnProxySource,
    Proxy,
    ProxyPool,
    RefreshingSource,
    proxy_label,
    with_credentials,
)
from kakuremino.core.safety import TargetNotAllowed, TargetUnresolvable, dns_timeout
from kakuremino.engines.curl_cffi_engine import CurlCffiEngine, CurlCffiEngineConfig
from kakuremino.engines.registry import engine_types
from kakuremino.log import fields, safe_url

logger = logging.getLogger(__name__)

# The longest an engine's health check may take (a solver's own request gives up sooner).
HEALTH_TIMEOUT = 20.0

IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE", "TRACE"})
# A solve is kept for other requests only from these: what a POST (a login) gets back is the caller's.
KEEPABLE_METHODS = frozenset({"GET", "HEAD"})
MAX_RETRY_DELAY = 30.0


class UnknownEngine(ValueError):
    pass


class NoRoute(Exception):
    pass


class AllEnginesFailed(Exception):
    """Every engine in the chain failed without a response."""

    def __init__(self, attempts: list[Attempt]):
        super().__init__("; ".join(f"{a.engine}: {a.error}" for a in attempts))
        self.attempts = attempts


class Busy(EngineError):
    """Every slot of an engine with `max_concurrent` stayed taken: not retried, the chain goes on."""


class PooledEngine(Protocol):
    """An engine that can be handed a proxy per request from its `proxy_pool`: the built-ins, and
    plugins whose settings declare `proxy_pool` and whose `fetch` takes `proxy`."""

    async def fetch(
        self, request: FetchRequest, proxy: str | None = None
    ) -> EngineResponse: ...


class Router:
    def __init__(self, config: Config):
        self.config = config
        types = engine_types()
        self.engines: dict[str, Engine] = {
            name: types[engine_config.type].create(
                engine_config, config.allow_private_targets
            )
            for name, engine_config in config.engines.items()
        }
        self.pools = {
            name: _build_pool(name, pool, config.allow_private_targets)
            for name, pool in config.proxy_pools.items()
        }
        self._refreshers: list[asyncio.Task[None]] = []
        self.clearances = ClearanceStore()
        # One solve per host at a time, so parallel requests wait and reuse it.
        self.solving = HostLocks()
        self.slots = {
            name: Slots(engine_config.max_concurrent)
            for name, engine_config in config.engines.items()
            if engine_config.max_concurrent
        }
        self.metrics = Metrics()
        self.memory = EngineMemory()
        self.engine_pools: dict[str, ProxyPool] = {}
        for name, engine_config in config.engines.items():
            pool_name = getattr(engine_config, "proxy_pool", None)
            if pool_name is not None:
                self.engine_pools[name] = self.pools[pool_name]

    def start_refreshing(self) -> None:
        """Needs a running event loop."""
        for pool in self.pools.values():
            for source in pool.refreshing:
                self._refreshers.append(asyncio.create_task(_refresh_forever(source)))

    async def stop_refreshing(self) -> None:
        for task in self._refreshers:
            task.cancel()
        await asyncio.gather(*self._refreshers, return_exceptions=True)
        self._refreshers.clear()

    async def fetch(
        self, request: FetchRequest, chain: list[str] | None = None
    ) -> FetchResult:
        """Fetch through `chain` (or the request's `engines`), or else through the chain of the
        first route matching the host."""
        # (key, remember_minutes) when the route remembers.
        memory: tuple[RouteHost, int] | None = None
        host = urlsplit(str(request.url)).hostname or ""
        if chain is None and request.engines:
            chain = request.engines
        if chain is not None:
            unknown = [name for name in chain if name not in self.engines]
            if unknown:
                raise UnknownEngine(
                    f"unknown engine(s) {unknown}; configured: {list(self.engines)}"
                )
        else:
            route = self.config.route_for(host)
            if route is None:
                raise NoRoute(f"no route matches host {host!r}")
            chain = route.chain
            if route.remember:
                memory = (
                    (self.config.routes.index(route), host),
                    route.remember_minutes,
                )
                chain = self._remembered_first(chain, *memory)

        attempts: list[Attempt] = []
        # check_target (in every engine, plugins too) reads the configured DNS timeout from here.
        token = dns_timeout.set(self.config.limits.dns_timeout_seconds)
        try:
            result = await self._reuse_clearance(host, chain, request, attempts)
            if result is None or result.blocked is not None:
                result = (
                    await self._run_chain(host, chain, request, attempts, memory)
                    or result
                )
        finally:
            dns_timeout.reset(token)
        if (
            memory is not None
            and result is not None
            and result.blocked is None
            and result.engine in chain
        ):
            self.memory.remember(memory[0], result.engine, memory[1])

        logger.info(
            "fetched" if result else "fetch failed",
            extra=fields(
                method=request.method,
                url=safe_url(str(request.url)),
                engine=result.engine if result else None,
                status=result.response.status if result else None,
                blocked=result.blocked if result else None,
                attempts=[asdict(a) for a in attempts],
            ),
        )
        if result is None:
            self.metrics.record_fetch("failed", attempts)
            raise AllEnginesFailed(attempts)
        self.metrics.record_fetch(
            "through" if result.blocked is None else "blocked", attempts
        )
        result.attempts = attempts
        return result

    async def try_engine(
        self, name: str, request: FetchRequest
    ) -> tuple[FetchResult | None, list[Attempt]]:
        """One engine on its own, with its retries, for probing: no route, engine memory, kept
        challenges or metrics. Its last response, if any, and every attempt."""
        attempts: list[Attempt] = []
        token = dns_timeout.set(self.config.limits.dns_timeout_seconds)
        try:
            result = await self._try_engine(name, request, attempts)
        finally:
            dns_timeout.reset(token)
        return result, attempts

    def metrics_text(self, version: str) -> str:
        """The counters, plus gauges read now, in Prometheus's text format."""
        remembered = sum(
            1
            for (route, _), _, age in self.memory.entries()
            if age < self.config.routes[route].remember_minutes * 60
        )
        proxies: Samples = []
        for name, pool in self.pools.items():
            states = [p["state"] for p in pool.status()["proxies"]]
            for state in ("ok", "benched"):
                proxies.append(({"pool": name, "state": state}, states.count(state)))
        return self.metrics.render(
            {
                "kakuremino_info": [({"version": version}, 1)],
                "kakuremino_remembered_hosts": [({}, remembered)],
                "kakuremino_reusable_challenges": [
                    ({}, len(self.clearances.entries()))
                ],
                "kakuremino_proxies": proxies,
                "kakuremino_engine_busy": [
                    ({"engine": name}, slots.busy) for name, slots in self.slots.items()
                ],
                "kakuremino_engine_waiting": [
                    ({"engine": name}, slots.waiting)
                    for name, slots in self.slots.items()
                ],
            }
        )

    async def check_health(self) -> list[HealthCheck]:
        return list(
            await asyncio.gather(
                *(self._check(name, engine) for name, engine in self.engines.items())
            )
        )

    async def _check(self, name: str, engine: Engine) -> HealthCheck:
        # Engines may have `async health() -> str | None` (the problem, or None); plugins too.
        check = getattr(engine, "health", None)
        if check is None:
            return HealthCheck(name, None)
        started = time.monotonic()
        try:
            error = await asyncio.wait_for(check(), HEALTH_TIMEOUT)
        except TimeoutError:
            error = f"no answer within {HEALTH_TIMEOUT:g} s"
        except EngineError as e:
            error = str(e)
        if error:
            logger.warning("engine unhealthy", extra=fields(engine=name, error=error))
        return HealthCheck(name, error is None, error, _ms_since(started))

    async def _run_chain(
        self,
        host: str,
        chain: list[str],
        request: FetchRequest,
        attempts: list[Attempt],
        memory: tuple[RouteHost, int] | None,
    ) -> FetchResult | None:
        result: FetchResult | None = None
        for name in chain:
            if self._solves_once(name, request):
                engine_result = await self._solve_once(
                    name, host, chain, request, attempts
                )
            else:
                engine_result = await self._try_engine(name, request, attempts)
                if engine_result is not None and engine_result.blocked is None:
                    self._keep_clearance(host, request, engine_result)
            if engine_result is not None:
                result = engine_result
                if result.blocked is None:
                    break
            if memory is not None and name == chain[0]:
                self._forget(memory[0], name)
        return result

    def _solves_once(self, name: str, request: FetchRequest) -> bool:
        """Whether parallel requests for one host share this engine's solve: it keeps solved
        challenges (`reuse_minutes`) and the method allows reusing them."""
        reuse = getattr(self.config.engines[name], "reuse_minutes", None)
        return bool(reuse) and request.method in IDEMPOTENT_METHODS

    async def _solve_once(
        self,
        name: str,
        host: str,
        chain: list[str],
        request: FetchRequest,
        attempts: list[Attempt],
    ) -> FetchResult | None:
        """One solve per host at a time: a request waits for a running solve, which keeps its
        challenge before it lets go, and tries that challenge (in parallel with the other
        waiters) before solving itself."""
        started = time.monotonic()
        limit = self._wait_limit(name, request)
        try:
            async with self.solving.hold(host, limit):
                pass
            reused = await self._reuse_clearance(host, chain, request, attempts)
            if reused is not None and reused.blocked is None:
                return reused
            left = limit - (time.monotonic() - started)
            async with self.solving.hold(host, left):
                # Another request may have solved it meanwhile.
                again = await self._reuse_clearance(host, chain, request, attempts)
                if again is not None and again.blocked is None:
                    return again
                result = await self._try_engine(name, request, attempts)
                if result is not None and result.blocked is None:
                    self._keep_clearance(host, request, result)
                return result or again or reused
        except WaitedTooLong:
            attempts.append(
                Attempt(
                    name,
                    _ms_since(started),
                    error=f"waited {limit:g} s for another request's solve of this host",
                )
            )
            return None

    def _wait_limit(self, name: str, request: FetchRequest) -> float:
        """For a solve or a slot: the engine's own `timeout` when it has one (solvers), else the
        request's."""
        timeout = getattr(self.config.engines[name], "timeout", None)
        return float(timeout) if timeout else request.timeout

    def _keep_clearance(
        self, host: str, request: FetchRequest, result: FetchResult
    ) -> None:
        """Every caller gets the kept cookies, so only from a solve that holds nobody's own state: a
        GET or HEAD without the caller's cookies that ended on the requested host (after a redirect
        elsewhere, the cookies are another site's)."""
        minutes = getattr(self.config.engines[result.engine], "reuse_minutes", None)
        shareable = (
            request.method in KEEPABLE_METHODS
            and not any(name.lower() == "cookie" for name in request.headers)
            and (urlsplit(result.response.url).hostname or "") == host
        )
        if (
            minutes
            and shareable
            and result.response.user_agent
            and result.response.cookies
        ):
            self.clearances.put(
                host,
                result.engine,
                result.response.user_agent,
                result.response.cookies,
                result.proxy_url,
                minutes,
            )

    async def _reuse_clearance(
        self,
        host: str,
        chain: list[str],
        request: FetchRequest,
        attempts: list[Attempt],
    ) -> FetchResult | None:
        """Only for methods safe to send twice: the chain follows a blocked reuse."""
        if request.method not in IDEMPOTENT_METHODS:
            return None
        clearance = self.clearances.get(host)
        if clearance is None or clearance.engine not in chain:
            return None
        result = await self._try_clearance(clearance, request, attempts)
        reused = result is not None and result.blocked is None
        if not reused:
            self.clearances.drop(host)
        logger.info(
            "solved challenge reused" if reused else "solved challenge dropped",
            extra=fields(host=host, engine=clearance.engine),
        )
        return result

    async def _try_clearance(
        self, clearance: Clearance, request: FetchRequest, attempts: list[Attempt]
    ) -> FetchResult | None:
        name = f"{clearance.engine} (reused)"
        # Cloudflare checks the cookie against the User-Agent, not the TLS fingerprint; impersonate the
        # browser family the User-Agent names anyway, so headers and fingerprint agree.
        family = "firefox" if "Firefox/" in clearance.user_agent else "chrome"
        settings = self.config.engines[clearance.engine]
        engine = CurlCffiEngine(
            CurlCffiEngineConfig(
                type="curl_cffi",
                impersonate=family,
                header_policy="passthrough",
                max_response_mb=settings.max_response_mb,
            ),
            self.config.allow_private_targets,
        )
        headers = {
            key: value
            for key, value in request.headers.items()
            if key.lower() not in ("user-agent", "cookie")
        }
        own_cookie = next(
            (v for k, v in request.headers.items() if k.lower() == "cookie"), ""
        )
        headers["User-Agent"] = clearance.user_agent
        headers["Cookie"] = "; ".join(filter(None, (clearance.cookie, own_cookie)))
        reuse_request = request.model_copy(update={"headers": headers, "engines": None})
        started = time.monotonic()
        label = proxy_label(clearance.proxy) if clearance.proxy else None
        try:
            response = await engine.fetch(reuse_request, proxy=clearance.proxy)
        except EngineError as e:
            attempts.append(
                Attempt(name, _ms_since(started), error=str(e), proxy=label)
            )
            return None
        blocked = detect_block(response)
        attempts.append(
            Attempt(name, _ms_since(started), response.status, blocked, proxy=label)
        )
        return FetchResult(response, name, blocked, proxy_url=clearance.proxy)

    def _remembered_first(
        self, chain: list[str], key: RouteHost, minutes: int
    ) -> list[str]:
        first = self.memory.get(key, minutes)
        # Always in the chain: only engines of this route's chain are remembered for its index.
        if first is None or first == chain[0]:
            return chain
        logger.info("remembered engine first", extra=fields(host=key[1], engine=first))
        return [first] + [name for name in chain if name != first]

    def _forget(self, key: RouteHost, name: str) -> None:
        if self.memory.get(key, 1440) == name:
            logger.info(
                "remembered engine forgotten", extra=fields(host=key[1], engine=name)
            )
        self.memory.forget(key, name)

    async def _try_engine(
        self, name: str, request: FetchRequest, attempts: list[Attempt]
    ) -> FetchResult | None:
        settings = self.config.engines[name]
        tries = 1 + (settings.retries if request.method in IDEMPOTENT_METHODS else 0)
        pool = self.engine_pools.get(name)
        host = urlsplit(str(request.url)).hostname or ""
        candidates = pool.candidates(host) if pool else []

        result: FetchResult | None = None
        for retry in range(tries):
            started = time.monotonic()
            # The next pool proxy per retry, but never one benched meanwhile (such as a refused
            # login): it would fail again.
            proxy = candidates[retry % len(candidates)] if candidates else None
            if (
                retry > 0
                and pool is not None
                and proxy is not None
                and pool.is_benched(proxy)
            ):
                break
            reason: RetryOn | None
            delay_hint: float | None = None
            try:
                if pool is not None and proxy is None:
                    raise EngineError("no usable proxy in the pool")
                response = await self._send(name, request, proxy)
            except (TargetNotAllowed, TargetUnresolvable):
                raise
            except EngineError as e:
                if pool is not None and proxy is not None and e.proxy_problem:
                    pool.report_failure(proxy, e.proxy_problem, str(e))
                attempts.append(
                    Attempt(
                        name,
                        _ms_since(started),
                        error=str(e),
                        proxy=_label(proxy),
                        retry=retry,
                    )
                )
                if isinstance(e, Busy):
                    break
                reason = "error"
            else:
                blocked = detect_block(response)
                attempts.append(
                    Attempt(
                        name,
                        _ms_since(started),
                        response.status,
                        blocked,
                        proxy=_label(proxy),
                        retry=retry,
                    )
                )
                proxy_url = proxy.url if proxy else getattr(settings, "proxy", None)
                result = FetchResult(response, name, blocked, proxy_url=proxy_url)
                if blocked is None:
                    if pool is not None and proxy is not None:
                        pool.report_success(proxy, host)
                    return result
                delay_hint = retry_after(response.headers.get("retry-after"))
                rate_limited = response.status == 429 or (
                    response.status == 503 and delay_hint is not None
                )
                reason = "rate_limited" if rate_limited else "blocked"

            if reason not in settings.retry_on or retry == tries - 1:
                break
            await _sleep(_delay(settings.backoff, retry, delay_hint))
        return result

    async def _send(
        self, name: str, request: FetchRequest, proxy: Proxy | None
    ) -> EngineResponse:
        slots = self.slots.get(name)
        if slots is None:
            return await self._fetch_with(name, request, proxy)
        limit = self._wait_limit(name, request)
        try:
            async with slots.hold(limit):
                return await self._fetch_with(name, request, proxy)
        except WaitedTooLong:
            raise Busy(f"all {slots.size} slots busy for {limit:g} s") from None

    async def _fetch_with(
        self, name: str, request: FetchRequest, proxy: Proxy | None
    ) -> EngineResponse:
        if proxy is None:
            return await self.engines[name].fetch(request)
        engine = cast(PooledEngine, self.engines[name])
        return await engine.fetch(request, proxy=proxy.url)


def _build_pool(name: str, config: ProxyPoolConfig, allow_private: bool) -> ProxyPool:
    user = config.username
    password = (
        config.password.get_secret_value() if config.password is not None else None
    )
    fixed: list[Proxy] = []
    refreshing: list[RefreshingSource] = []
    for source in config.sources:
        if isinstance(source, UrlsSource):
            fixed += [
                Proxy(with_credentials(url, user, password)) for url in source.urls
            ]
            continue
        if isinstance(source, DnsSource):
            for url in source.templates():
                dns = DnsProxySource(
                    with_credentials(url, user, password),
                    source.refresh_minutes,
                    source.ipv6,
                )
                dns.refresh()  # Before any request needs the pool.
                refreshing.append(dns)
            continue
        dynamic: RefreshingSource
        if isinstance(source, ListSource):
            dynamic = ListProxySource(
                source.location,
                source.scheme,
                user,
                password,
                source.refresh_minutes,
                allow_private=allow_private,
            )
        elif isinstance(source, NordVpnSource):
            options = source.nordvpn
            dynamic = NordVpnProxySource(
                user,
                password,
                options.countries,
                options.max_load,
                options.refresh_minutes,
                options.protocol,
            )
        else:
            assert_never(source)
        dynamic.refresh()  # Before any request needs the pool.
        refreshing.append(dynamic)
    return ProxyPool(
        name,
        fixed,
        rotation=config.rotation,
        sticky_minutes=config.sticky_minutes,
        refusal_scope=config.refusal_scope,
        refreshing=refreshing,
    )


async def _refresh_forever(source: RefreshingSource) -> None:
    while True:
        await _sleep(source.refresh_minutes * 60)
        try:
            await asyncio.to_thread(source.refresh)
        except Exception:
            # Sources handle expected failures themselves; anything else must not end the
            # loop silently and leave the pool stale for good.
            logger.exception("proxy source refresh failed; trying again next time")


def retry_after(value: str | None) -> float | None:
    """A Retry-After header (seconds, or an HTTP date) as seconds to wait."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


def _delay(backoff: float, retry: int, hint: float | None) -> float:
    """Retry-After when given, else `backoff` doubling per retry with ±20 % jitter; capped."""
    if hint is not None:
        return min(hint, MAX_RETRY_DELAY)
    return min(backoff * 2.0**retry * random.uniform(0.8, 1.2), MAX_RETRY_DELAY)


async def _sleep(seconds: float) -> None:
    # Seam: tests record the delays instead of waiting.
    await asyncio.sleep(seconds)


def _label(proxy: Proxy | None) -> str | None:
    return proxy.label if proxy else None


def _ms_since(started: float) -> int:
    return round((time.monotonic() - started) * 1000)
