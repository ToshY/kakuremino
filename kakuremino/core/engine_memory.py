"""Which engine last got through, per route and host, for routes with `remember: true`.

A memory lasts `remember_minutes` from when it was made, not from the last success, so a slow engine
(a browser) can't stay first for good once a cheaper one works again.
"""

import time
from collections import OrderedDict

RouteHost = tuple[int, str]


class EngineMemory:
    MAX_HOSTS = 10_000

    def __init__(self) -> None:
        # (engine name, when remembered), oldest first.
        self._entries: OrderedDict[RouteHost, tuple[str, float]] = OrderedDict()

    def get(self, key: RouteHost, minutes: int) -> str | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        name, since = entry
        if _now() - since > minutes * 60:
            del self._entries[key]
            return None
        return name

    def remember(self, key: RouteHost, name: str, minutes: int) -> None:
        """An unexpired memory of the same engine keeps its start time."""
        if self.get(key, minutes) != name:
            self._entries[key] = (name, _now())
        self._entries.move_to_end(key)
        while len(self._entries) > self.MAX_HOSTS:
            self._entries.popitem(last=False)

    def entries(self) -> list[tuple[RouteHost, str, float]]:
        """With the seconds since remembered, oldest first; expired ones too, since how long a
        memory lasts is the route's `remember_minutes`."""
        now = _now()
        return [
            (key, name, now - since) for key, (name, since) in self._entries.items()
        ]

    def forget(self, key: RouteHost, name: str) -> None:
        entry = self._entries.get(key)
        if entry is not None and entry[0] == name:
            del self._entries[key]


def _now() -> float:
    # Seam: tests replace the clock.
    return time.monotonic()
