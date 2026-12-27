"""Every built-in adapter must pass the public contract kit (everstate.testing)."""

from __future__ import annotations

import uuid

import pytest

from everstate import Settings
from everstate.registry import BuildContext, registry
from everstate.testing import (
    check_cache, check_directory, check_events, check_index, check_store, check_store_concurrency,
)

from .conftest import REDIS_UP, REDIS_URL

pytestmark = pytest.mark.asyncio

BACKENDS = ["memory", pytest.param("redis", marks=[pytest.mark.redis, pytest.mark.skipif(not REDIS_UP, reason="no Redis")])]


def _settings() -> Settings:
    s = Settings(profile="local")
    s.redis.url, s.redis.key_prefix, s.embedding.dimensions = REDIS_URL, f"contract-{uuid.uuid4().hex[:6]}", 8
    return s


async def _run(port: str, name: str, check) -> None:
    ctx = BuildContext()
    try:
        await check(registry.build(port, name, _settings(), ctx))
    finally:
        await ctx.aclose()


@pytest.mark.parametrize("name", BACKENDS)
async def test_store_contract(name):
    await _run("store", name, check_store)


@pytest.mark.parametrize("name", BACKENDS)
async def test_store_concurrency_contract(name):
    await _run("store", name, check_store_concurrency)


@pytest.mark.parametrize("name", BACKENDS)
async def test_directory_contract(name):
    await _run("directory", name, check_directory)


@pytest.mark.parametrize("name", BACKENDS)
async def test_index_contract(name):
    await _run("index", name, check_index)


@pytest.mark.parametrize("name", BACKENDS)
async def test_cache_contract(name):
    await _run("cache", name, check_cache)


@pytest.mark.parametrize("name", BACKENDS)
async def test_events_contract(name):
    await _run("events", name, check_events)


@pytest.mark.parametrize("backend,modules", [("query_engine", {"search", "ft", "valkey-search"}),
                                             ("vectorset", {"vectorset"})])
async def test_redis_vector_backends_contract_when_available(backend, modules):
    """Both Redis vector engines (Query Engine FT.* and Redis 8 Vector Sets), when the server has them."""
    if not REDIS_UP:
        pytest.skip("no Redis")
    import redis

    available = {m[b"name"].decode().lower() for m in redis.Redis.from_url(REDIS_URL).module_list()}
    if not available & modules:
        pytest.skip(f"Redis server lacks {backend}")
    s = _settings()
    s.redis.vector_backend = backend
    ctx = BuildContext()
    try:
        await check_index(registry.build("index", "redis", s, ctx))
    finally:
        await ctx.aclose()
