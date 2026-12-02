"""Tests for cache_manager.py."""
import asyncio
import pytest
from cache_manager import CacheManager


@pytest.fixture
async def cache():
    c = CacheManager(max_entries=10, cleanup_interval=1)
    await c.start()
    # Override TTLs for fast testing
    c.ttl["metadata"] = 2
    yield c
    await c.stop()


async def test_set_and_get(cache):
    cache.set("key1", "value1", "metadata")
    assert cache.get("key1") == "value1"


async def test_get_missing(cache):
    assert cache.get("nonexistent") is None


async def test_ttl_expiry(cache):
    cache.set("temp", "data", "metadata")
    await asyncio.sleep(3)
    assert cache.get("temp") is None


async def test_stats(cache):
    cache.set("a", 1, "metadata")
    cache.set("b", 2, "metadata")
    stats = cache.stats()
    assert stats["total_entries"] == 2
    assert stats["active"] == 2


async def test_clear(cache):
    cache.set("a", 1, "metadata")
    cache.set("b", 2, "metadata")
    await cache.clear()
    assert cache.stats()["total_entries"] == 0


async def test_max_entries_eviction():
    c = CacheManager(max_entries=3, cleanup_interval=100)
    await c.start()
    c.set("a", 1, "metadata")
    c.set("b", 2, "metadata")
    c.set("c", 3, "metadata")
    c.set("d", 4, "metadata")  # should evict oldest
    assert c.stats()["total_entries"] <= 3
    await c.stop()
