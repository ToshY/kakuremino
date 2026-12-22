"""Solved challenges kept per host, for browser engines with `reuse_minutes`.

A browser's cookies (such as `cf_clearance`) and User-Agent let a plain curl_cffi request through for a
while: Cloudflare checks the cookie against the User-Agent and the IP, not the TLS fingerprint, so the
reuse goes through the browser's proxy. Cookie values are secrets: never logged.
"""

import time
from collections import OrderedDict
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Clearance:
    engine: str
    user_agent: str
    # A Cookie header: name=value pairs.
    cookie: str = field(repr=False)
    # Credentials included.
    proxy: str | None = field(repr=False)
    until: float


class ClearanceStore:
    MAX_HOSTS = 10_000

    def __init__(self) -> None:
        self._entries: OrderedDict[str, Clearance] = OrderedDict()

    def get(self, host: str) -> Clearance | None:
        clearance = self._entries.get(host)
        if clearance is not None and _now() > clearance.until:
            del self._entries[host]
            return None
        return clearance

    def put(
        self,
        host: str,
        engine: str,
        user_agent: str,
        set_cookies: list[str],
        proxy: str | None,
        minutes: int,
    ) -> None:
        cookie = "; ".join(
            pair
            for line in set_cookies
            if "=" in (pair := line.split(";", 1)[0].strip())
        )
        if not cookie or not user_agent:
            return
        self._entries[host] = Clearance(
            engine, user_agent, cookie, proxy, _now() + minutes * 60
        )
        self._entries.move_to_end(host)
        while len(self._entries) > self.MAX_HOSTS:
            self._entries.popitem(last=False)

    def entries(self) -> list[tuple[str, Clearance, float]]:
        """Unexpired ones with their seconds left, oldest first."""
        now = _now()
        return [
            (host, clearance, clearance.until - now)
            for host, clearance in self._entries.items()
            if clearance.until > now
        ]

    def drop(self, host: str) -> None:
        self._entries.pop(host, None)


def _now() -> float:
    # Seam: tests replace the clock.
    return time.monotonic()
