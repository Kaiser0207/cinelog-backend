"""Small, process-local sliding-window rate limiter.

The service currently runs as a single Render worker, so an in-memory limiter
is a useful first line of defence. It is deliberately namespaced: traffic to
one public feature must not consume another feature's allowance.

For multiple workers, configure a shared gateway/Redis limiter as the
authoritative layer and keep this module as a cheap per-worker backstop.
"""
from __future__ import annotations

import ipaddress
import os
import threading
import time
from collections import deque
from dataclasses import dataclass

_DEFAULT_WINDOW = float(os.getenv("AI_SEARCH_RATE_WINDOW", "60"))
_DEFAULT_MAX = int(os.getenv("AI_SEARCH_RATE_LIMIT", "5"))
_DEFAULT_GLOBAL_WINDOW = float(os.getenv("AI_SEARCH_GLOBAL_WINDOW", "60"))
_DEFAULT_GLOBAL_MAX = int(os.getenv("AI_SEARCH_GLOBAL_LIMIT", "30"))
_MAX_BUCKETS = max(100, int(os.getenv("RATE_LIMIT_MAX_BUCKETS", "5000")))
_TRUST_PROXY_HEADERS = os.getenv("TRUST_PROXY_HEADERS", "false").lower() in {
    "1", "true", "yes",
}


@dataclass
class _Bucket:
    hits: deque[float]
    last_seen: float
    window: float


_hits: dict[tuple[str, str], _Bucket] = {}
_global_hits: dict[str, _Bucket] = {}
_lock = threading.Lock()


def _valid_ip(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


def client_ip(request) -> str:
    """Return a stable caller address without trusting spoofable headers.

    Proxy headers are ignored by default. On Render (or another known reverse
    proxy), set ``TRUST_PROXY_HEADERS=true``. When enabled we use the right-most
    valid X-Forwarded-For address: a proxy appends that hop, whereas a client
    can pre-populate values only to its left.
    """
    peer = _valid_ip(request.client.host if request.client else None)
    if _TRUST_PROXY_HEADERS:
        forwarded = request.headers.get("x-forwarded-for", "")
        for value in reversed(forwarded.split(",")):
            candidate = _valid_ip(value)
            if candidate:
                return candidate
        real_ip = _valid_ip(request.headers.get("x-real-ip"))
        if real_ip:
            return real_ip
    return peer or "unknown"


def _prune(bucket: _Bucket, now: float) -> None:
    while bucket.hits and now - bucket.hits[0] >= bucket.window:
        bucket.hits.popleft()


def _bound_memory(now: float) -> None:
    """Sweep stale buckets and evict least-recently-seen entries if necessary."""
    if len(_hits) <= _MAX_BUCKETS:
        return
    stale = []
    for key, bucket in _hits.items():
        _prune(bucket, now)
        if not bucket.hits:
            stale.append(key)
    for key in stale:
        _hits.pop(key, None)
    overflow = len(_hits) - _MAX_BUCKETS
    if overflow > 0:
        oldest = sorted(_hits, key=lambda key: _hits[key].last_seen)[:overflow]
        for key in oldest:
            _hits.pop(key, None)


def check_rate_limit(
    identifier: str,
    *,
    scope: str = "default",
    max_requests: int = _DEFAULT_MAX,
    window: float = _DEFAULT_WINDOW,
) -> bool:
    """Return whether ``identifier`` may make another request in ``scope``."""
    if max_requests <= 0 or window <= 0:
        return False
    now = time.monotonic()
    key = (scope, identifier[:128])
    with _lock:
        bucket = _hits.get(key)
        if bucket is None:
            bucket = _Bucket(deque(), now, window)
            _hits[key] = bucket
        bucket.window = window
        bucket.last_seen = now
        _prune(bucket, now)
        if len(bucket.hits) >= max_requests:
            _bound_memory(now)
            return False
        bucket.hits.append(now)
        _bound_memory(now)
        return True


def check_global_rate_limit(
    *,
    scope: str = "default",
    max_requests: int = _DEFAULT_GLOBAL_MAX,
    window: float = _DEFAULT_GLOBAL_WINDOW,
) -> bool:
    """Sliding-window cap for all callers combined within one feature scope."""
    if max_requests <= 0 or window <= 0:
        return False
    now = time.monotonic()
    with _lock:
        bucket = _global_hits.get(scope)
        if bucket is None:
            bucket = _Bucket(deque(), now, window)
            _global_hits[scope] = bucket
        bucket.window = window
        bucket.last_seen = now
        _prune(bucket, now)
        if len(bucket.hits) >= max_requests:
            return False
        bucket.hits.append(now)
        return True


def reset_rate_limits() -> None:
    """Clear process-local state. Intended for tests and controlled maintenance."""
    with _lock:
        _hits.clear()
        _global_hits.clear()
