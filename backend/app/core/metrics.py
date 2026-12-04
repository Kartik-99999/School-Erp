"""In-process API metrics (G18 observability foundations).

No external dependencies: a middleware records per-route counts, status
breakdown, and latency samples (bounded deques), plus explicit security /
payment signal counters incremented at the relevant code sites. Served as
JSON at GET /metrics (counts and latencies only — no PII, no tenant data,
safe to scrape unauthenticated like /health).

Cumulative since boot; a scraper computes rates. ``reset()`` exists for tests.
"""

import re
import threading
import time
from collections import defaultdict, deque

_lock = threading.Lock()
_counts: dict = defaultdict(int)  # (method, route, status_class) -> n
_lat: dict = {}  # (method, route) -> deque[maxlen] of seconds
_max_lat: dict = {}  # (method, route) -> max seconds
_signals: dict = defaultdict(int)  # named security/payment signals -> n
_booted_at = time.time()

_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_NUM = re.compile(r"/\d+(?=/|$)")


def sanitize(path: str) -> str:
    """Collapse ID segments so raw paths can't explode metric cardinality."""
    path = _UUID.sub("{id}", path)
    return _NUM.sub("/{n}", path)


def route_key(path: str, path_params: dict | None) -> str:
    """Full path with every routed param collapsed to ``{name}`` (exact —
    covers UUID and string slugs alike), plus UUID/numeric collapsing for
    unmatched (404) paths so probes can't explode cardinality either."""
    if path_params:
        by_value = {}
        for name, value in path_params.items():
            by_value.setdefault(str(value), name)
        path = "/".join("{%s}" % by_value[s] if s in by_value else s for s in path.split("/"))
    return sanitize(path)


def observe_request(method: str, route: str, status: int, seconds: float) -> None:
    cls = f"{status // 100}xx"
    key = (method, route)
    with _lock:
        _counts[(method, route, cls)] += 1
        d = _lat.get(key)
        if d is None:
            d = _lat[key] = deque(maxlen=128)
        d.append(seconds)
        if seconds > _max_lat.get(key, 0.0):
            _max_lat[key] = seconds


def inc(signal: str, n: int = 1) -> None:
    """Increment a named signal counter (login failures, refresh reuse,
    reconcile outcomes, ...)."""
    with _lock:
        _signals[signal] += n


def _pct(sorted_samples, q: float):
    if not sorted_samples:
        return None
    i = min(len(sorted_samples) - 1, int(len(sorted_samples) * q))
    return round(sorted_samples[i] * 1000, 1)


def snapshot(pool: dict | None = None) -> dict:
    """Point-in-time metrics payload for GET /metrics."""
    with _lock:
        routes = {}
        pairs = {(m, r) for (m, r, _) in _counts} | set(_lat)
        for method, route in pairs:
            k = f"{method} {route}"
            e = routes.setdefault(k, {"count": 0, "2xx": 0, "4xx": 0, "5xx": 0})
            for cls in ("2xx", "4xx", "5xx"):
                n = _counts.get((method, route, cls), 0)
                e[cls] += n
                e["count"] += n
            samples = sorted(_lat.get((method, route), []))
            if samples:
                e["latency_ms"] = {
                    "p50": _pct(samples, 0.50),
                    "p95": _pct(samples, 0.95),
                    "max": round(_max_lat.get((method, route), 0.0) * 1000, 1),
                    "samples": len(samples),
                }
        signals = dict(_signals)
    return {
        "uptime_seconds": round(time.time() - _booted_at, 1),
        "routes": routes,
        "signals": signals,
        "db_pool": pool or {},
    }


def reset() -> None:
    with _lock:
        _counts.clear()
        _lat.clear()
        _max_lat.clear()
        _signals.clear()
