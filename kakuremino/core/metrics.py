"""Counters and timings for `GET /api/v1/metrics`, in Prometheus's text format.

Label values only from bounded sets (engine names, outcomes, detect.py's block reasons, pool names): never
a host or URL, which would make the series unbounded and show which sites are fetched.
"""

from collections import defaultdict

from kakuremino.core.models import Attempt

# Upper bounds of the attempt duration histogram, in seconds; +Inf is added when rendering.
BUCKETS = (0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120)

HELP = {
    "kakuremino_info": ("gauge", "Always 1; the version is a label."),
    "kakuremino_fetches_total": (
        "counter",
        "Fetches by outcome: through, blocked (every engine blocked) or failed (no engine answered).",
    ),
    "kakuremino_attempts_total": (
        "counter",
        "Engine attempts by engine and outcome (through, blocked, error); reason for blocked ones.",
    ),
    "kakuremino_attempt_seconds": ("histogram", "How long engine attempts took."),
    "kakuremino_remembered_hosts": (
        "gauge",
        "Hosts with a remembered engine (routes with remember).",
    ),
    "kakuremino_reusable_challenges": (
        "gauge",
        "Hosts with a solved challenge kept for reuse (engines with reuse_minutes).",
    ),
    "kakuremino_proxies": ("gauge", "Proxies per pool and state (ok, benched)."),
    "kakuremino_engine_busy": (
        "gauge",
        "Attempts running now, per engine with max_concurrent.",
    ),
    "kakuremino_engine_waiting": (
        "gauge",
        "Attempts waiting for a free slot, per engine with max_concurrent.",
    ),
}

Labels = tuple[tuple[str, str], ...]
Samples = list[tuple[dict[str, str], float]]


class Metrics:
    def __init__(self) -> None:
        self._counters: dict[str, dict[Labels, float]] = defaultdict(
            lambda: defaultdict(float)
        )
        # Per engine: count per bucket (not cumulative), sum and count.
        self._buckets: dict[str, list[int]] = {}
        self._sums: dict[str, float] = defaultdict(float)
        self._counts: dict[str, int] = defaultdict(int)

    def record_fetch(self, outcome: str, attempts: list[Attempt]) -> None:
        self._count("kakuremino_fetches_total", outcome=outcome)
        for attempt in attempts:
            if attempt.error is not None:
                self._count(
                    "kakuremino_attempts_total", engine=attempt.engine, outcome="error"
                )
            elif attempt.blocked is not None:
                self._count(
                    "kakuremino_attempts_total",
                    engine=attempt.engine,
                    outcome="blocked",
                    reason=attempt.blocked,
                )
            else:
                self._count(
                    "kakuremino_attempts_total",
                    engine=attempt.engine,
                    outcome="through",
                )
            self._observe(attempt.engine, attempt.elapsed_ms / 1000)

    def render(self, gauges: dict[str, Samples]) -> str:
        lines: list[str] = []
        for name, samples in self._counters.items():
            _header(lines, name)
            for labels, value in samples.items():
                lines.append(_sample(name, dict(labels), value))
        if self._buckets:
            _header(lines, "kakuremino_attempt_seconds")
            for engine, counts in self._buckets.items():
                self._histogram(lines, engine, counts)
        for name, gauge in gauges.items():
            if not gauge:
                continue
            _header(lines, name)
            for labels_dict, value in gauge:
                lines.append(_sample(name, labels_dict, value))
        return "\n".join(lines) + "\n"

    def _count(self, name: str, **labels: str) -> None:
        self._counters[name][tuple(labels.items())] += 1

    def _observe(self, engine: str, seconds: float) -> None:
        counts = self._buckets.setdefault(engine, [0] * len(BUCKETS))
        for i, bound in enumerate(BUCKETS):
            if seconds <= bound:
                counts[i] += 1
                break
        self._sums[engine] += seconds
        self._counts[engine] += 1

    def _histogram(self, lines: list[str], engine: str, counts: list[int]) -> None:
        name = "kakuremino_attempt_seconds"
        cumulative = 0
        for bound, count in zip(BUCKETS, counts, strict=True):
            cumulative += count
            lines.append(
                _sample(
                    f"{name}_bucket", {"engine": engine, "le": f"{bound:g}"}, cumulative
                )
            )
        lines.append(
            _sample(
                f"{name}_bucket", {"engine": engine, "le": "+Inf"}, self._counts[engine]
            )
        )
        lines.append(_sample(f"{name}_sum", {"engine": engine}, self._sums[engine]))
        lines.append(_sample(f"{name}_count", {"engine": engine}, self._counts[engine]))


def _header(lines: list[str], name: str) -> None:
    kind, text = HELP[name]
    lines.append(f"# HELP {name} {text}")
    lines.append(f"# TYPE {name} {kind}")


def _sample(name: str, labels: dict[str, str], value: float) -> str:
    if labels:
        inner = ",".join(f'{key}="{escape(text)}"' for key, text in labels.items())
        name = f"{name}{{{inner}}}"
    # Whole numbers without a fraction, others in full precision (never rounded like :g would).
    number = str(int(value)) if float(value).is_integer() else repr(float(value))
    return f"{name} {number}"


def escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
