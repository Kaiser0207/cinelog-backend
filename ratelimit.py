"""Tiny in-memory, per-IP rate limiter (no external dependencies).

Used to protect the public AI semantic-search endpoint from burning the
Gemini free-tier quota when a visitor — or a bot — spams it. State is kept
per process; on Render's single free-tier worker that is sufficient. Limits
are configurable via env vars so you can tune them without a code redeploy:

    AI_SEARCH_RATE_LIMIT   max requests per window per IP   (default 5)
    AI_SEARCH_RATE_WINDOW  window length in seconds         (default 60)
"""
from __future__ import annotations

import os
import time
import threading
from collections import defaultdict, deque

_WINDOW = float(os.getenv("AI_SEARCH_RATE_WINDOW", "60"))
_MAX = int(os.getenv("AI_SEARCH_RATE_LIMIT", "5"))

_hits: dict[str, deque] = defaultdict(deque)
_lock = threading.Lock()


def client_ip(request) -> str:
    """Best-effort real client IP behind Render's reverse proxy."""
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def check_rate_limit(ip: str, *, max_requests: int = _MAX, window: float = _WINDOW) -> bool:
    """Return True if allowed; False if `ip` exceeded `max_requests` within `window`."""
    now = time.monotonic()
    with _lock:
        dq = _hits[ip]
        # Drop timestamps that have fallen out of the sliding window.
        while dq and now - dq[0] > window:
            dq.popleft()
        if len(dq) >= max_requests:
            return False
        dq.append(now)
        # Bound memory: occasionally sweep emptied buckets.
        if len(_hits) > 5000:
            for k in [k for k, v in _hits.items() if not v]:
                _hits.pop(k, None)
        return True
