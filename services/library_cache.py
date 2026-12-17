"""Process-local cache for the library snapshot served by ``GET /api/library``.

Every write that can change what the library shows calls ``invalidate()``
*after* its transaction commits. Each call bumps a generation number, and a
snapshot is stored only if the generation is still the one seen before its
query started. A read that raced a write therefore cannot leave a snapshot
from before the write in the cache, whichever of the two finishes first.

A failed load stores nothing, and entries expire after ``TTL_SECONDS`` as a
backstop for writes made outside this process.
"""
from __future__ import annotations

import threading
import time
from typing import Callable

TTL_SECONDS = 60.0

_lock = threading.Lock()
_generation = 0
_entry: tuple[int, float, list] | None = None


def invalidate() -> None:
    """Drop the cached snapshot. Call after committing a library-visible write."""
    global _generation, _entry
    with _lock:
        _generation += 1
        _entry = None


def get(loader: Callable[[], list]) -> list:
    """Return the cached snapshot, loading it with ``loader`` when needed."""
    global _entry
    with _lock:
        generation = _generation
        entry = _entry
    if entry is not None and entry[0] == generation and entry[1] > time.monotonic():
        return entry[2]
    items = loader()
    with _lock:
        if _generation == generation:
            _entry = (generation, time.monotonic() + TTL_SECONDS, items)
    return items
