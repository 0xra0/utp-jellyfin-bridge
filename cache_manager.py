"""
TTL-based async cache for search results, metadata, and images.
"""
from __future__ import annotations

import time
import asyncio
import logging
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class CacheEntry:
    value: Any
    expires_at: float
    created_at: float = field(default_factory=time.time)


class CacheManager:
    """In-memory TTL cache with size limit and background cleanup."""

    def __init__(
        self,
        max_entries: int = 1000,
        cleanup_interval: float = 300.0,
    ):
        self._store: OrderedDict[str, CacheEntry] = OrderedDict()
        self._max = max_entries
        self._cleanup_interval = cleanup_interval
        self._cleanup_task: asyncio.Task | None = None
        # TTL presets (seconds)
        self.ttl = {
            "search": 300,        # 5 min — torrent search results
            "torrent_detail": 600, # 10 min — single torrent details
            "user": 60,            # 1 min — user account info
            "metadata": 3600,      # 1 hour — movie/show metadata
            "library": 600,        # 10 min — Jellyfin library
            "image": 86400,        # 24 hours — cached images
        }

    async def start(self):
        if self._cleanup_task is None:
            self._cleanup_task = asyncio.create_task(self._cleanup_loop())

    async def stop(self):
        if self._cleanup_task:
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
            self._cleanup_task = None

    def get(self, key: str) -> Any | None:
        entry = self._store.get(key)
        if entry is None:
            return None
        if time.time() > entry.expires_at:
            del self._store[key]
            return None
        self._store.move_to_end(key)
        return entry.value

    def set(self, key: str, value: Any, ttl: float | str = 300):
        if isinstance(ttl, str):
            ttl = self.ttl.get(ttl, 300)
        self._store[key] = CacheEntry(
            value=value, expires_at=time.time() + ttl
        )
        self._store.move_to_end(key)
        while len(self._store) > self._max:
            self._store.popitem(last=False)

    def invalidate(self, prefix: str = ""):
        if not prefix:
            self._store.clear()
        else:
            keys = [k for k in self._store if k.startswith(prefix)]
            for k in keys:
                del self._store[k]

    def stats(self) -> dict:
        now = time.time()
        active = sum(1 for e in self._store.values() if now <= e.expires_at)
        expired = len(self._store) - active
        return {
            "total_entries": len(self._store),
            "active": active,
            "expired": expired,
            "max_entries": self._max,
        }

    async def clear(self):
        """Remove all cached entries."""
        self._store.clear()
        logger.info("Cache cleared")

    async def _cleanup_loop(self):
        while True:
            await asyncio.sleep(self._cleanup_interval)
            now = time.time()
            removed = 0
            for key in list(self._store):
                if now > self._store[key].expires_at:
                    del self._store[key]
                    removed += 1
            if removed:
                logger.debug("Cache cleanup: removed %d expired entries", removed)
