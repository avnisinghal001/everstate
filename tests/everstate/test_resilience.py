"""Failure behaviour: caches, indexes and model calls can fail without corrupting state."""

from __future__ import annotations

import asyncio

import pytest

from everstate import Everstate, MemoryStatus, Scope
from everstate.domain import LLMError
from everstate.serving import SafeCache, call_with_retries, is_transient

from .conftest import ACTOR, TENANT, make_settings

pytestmark = pytest.mark.asyncio
USER = Scope.parse("user:ada")


class BrokenCache:
    async def get(self, key):
        raise ConnectionError("cache down")

    async def get_many(self, keys):
        raise ConnectionError("cache down")

    async def set(self, key, value, *, ttl_seconds=None):
        raise ConnectionError("cache down")

    async def delete(self, *keys):
        raise ConnectionError("cache down")

    async def incr(self, key):
        raise ConnectionError("cache down")


async def test_a_dead_cache_degrades_to_misses():
    es = Everstate.from_settings(make_settings("local"))
    es.rt.cache = SafeCache(BrokenCache())
    es.rt.embedder.__dict__["_cache"] = es.rt.cache        # the embedding cache shares the broken cache
    await es.remember(TENANT, ACTOR, scope=USER, key="editor", content="Ada uses Zed for code.")
    result = await es.recall(TENANT, "Which editor does Ada use for code?", scopes=[USER])
    assert result.memories and not result.cache_hit
    receipt = await es.forget(TENANT, ACTOR, [result.memories[0].memory.id])
    assert receipt.planes["store"] == 1 and es.rt.cache.errors > 0


async def test_lost_generation_key_cannot_resurrect_stale_recalls(es):
    await es.remember(TENANT, ACTOR, scope=USER, key="editor", content="Ada uses Vim for code.")
    assert (await es.recall(TENANT, "Which editor does Ada use for code?", scopes=[USER])).memories     # cached under token G1
    await es.rt.cache.delete(f"gen:{TENANT}")                                       # evicted / flushed
    await es.remember(TENANT, ACTOR, scope=USER, key="editor", content="Ada uses Zed for code.")
    result = await es.recall(TENANT, "Which editor does Ada use for code?", scopes=[USER])
    assert [m.memory.content for m in result.memories] == ["Ada uses Zed for code."]


async def test_failed_index_write_never_leaks_and_reindex_repairs():
    es = Everstate.from_settings(make_settings("local"))
    real_upsert = es.rt.index.upsert

    async def failing_upsert(tenant, entries):
        raise ConnectionError("index unavailable")

    es.rt.index.upsert = failing_upsert
    v1 = await es.remember(TENANT, ACTOR, scope=USER, key="editor", content="Ada uses Zed for code.")
    stored = await es.rt.store.get_many(TENANT, [v1.id])
    assert stored and stored[0].status is MemoryStatus.ACTIVE                       # the store committed
    repair = await es.rt.events.read(TENANT, kinds=["index.repair_needed"])
    assert repair and v1.id in repair[0].payload["memory_ids"]
    assert not (await es.recall(TENANT, "Which editor does Ada use for code?", scopes=[USER], use_cache=False)).memories

    es.rt.index.upsert = real_upsert
    assert await es.reindex(TENANT) == 1
    assert (await es.recall(TENANT, "Which editor does Ada use for code?", scopes=[USER], use_cache=False)).memories[0].memory.id == v1.id


async def test_stale_index_entries_are_filtered_by_the_store(es):
    v1 = await es.remember(TENANT, ACTOR, scope=USER, key="editor", content="Ada uses Vim for code.")
    v2 = await es.remember(TENANT, ACTOR, scope=USER, key="editor", content="Ada uses Zed for code.")
    if not es.rt.index.colocated:   # simulate a lost index delete: v1's vector is still in the index
        from everstate.ports import IndexEntry
        await es.rt.index.upsert(TENANT, [IndexEntry(v1.id, list(v1.embedding), USER.key, v1.kind.value)])
    result = await es.recall(TENANT, "Which editor does Ada use for code, Vim?", scopes=[USER], use_cache=False)
    assert [m.memory.id for m in result.memories] == [v2.id]


async def test_retries_only_transient_failures():
    attempts = {"n": 0}

    async def flaky():
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise RuntimeError("503 Service Unavailable")
        return "ok"

    assert await call_with_retries(flaky, timeout=1, retries=3, base_delay=0.001) == "ok" and attempts["n"] == 3

    async def broken():
        attempts["n"] += 1
        raise ValueError("bad request")

    attempts["n"] = 0
    with pytest.raises(ValueError):
        await call_with_retries(broken, timeout=1, retries=3, base_delay=0.001)
    assert attempts["n"] == 1

    async def slow():
        await asyncio.sleep(1)

    with pytest.raises(asyncio.TimeoutError):
        await call_with_retries(slow, timeout=0.01, retries=1, base_delay=0.001)
    assert is_transient(TimeoutError()) and is_transient(RuntimeError("429 Too Many Requests"))
    assert not is_transient(KeyError("x"))


async def test_llm_failure_during_consolidation_leaves_events_for_a_retry():
    es = Everstate.from_settings(make_settings("local"))
    real = es.rt.llm.inner

    class Down:
        model_id = "down"

        async def generate(self, request):
            raise RuntimeError("model is down")

    es.rt.llm.inner = Down()
    await es.observe(TENANT, ACTOR, "My favorite language is Python.", session_id="s")
    with pytest.raises(LLMError):
        await es.end_session(TENANT, ACTOR, "s", target=USER)
    es.rt.llm.inner = real
    state = await es.end_session(TENANT, ACTOR, "s", target=USER)                  # same events, processed now
    assert [p.key for p in state.proposals] == ["favorite_language"]


async def test_embedding_timeouts_apply_per_chunk():
    from everstate.serving import ResilientEmbedder

    class Slow:
        model_id, dimensions = "slow", 4
        calls: list[int] = []

        async def embed(self, texts, *, task=None):
            self.calls.append(len(texts))
            await asyncio.sleep(0.01 * len(texts))        # 10 ms per text
            return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

    inner = Slow()
    emb = ResilientEmbedder(inner, timeout=0.15, retries=0, batch_size=8)   # 50 texts in one call would take 0.5 s
    assert len(await emb.embed([f"t{i}" for i in range(50)])) == 50
    assert inner.calls == [8, 8, 8, 8, 8, 8, 2]
