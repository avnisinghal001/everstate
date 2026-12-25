"""Edge cases around the five review findings (test_everstate_review.py), run on every
available backend: interrupted deletion, cache validity, malformed model output,
consolidation leases and the event cursor, plus partial batch failures."""

from __future__ import annotations

import asyncio
import time
from unittest.mock import patch

import pytest

from everstate import Everstate, MemoryKind, MemoryService, MemoryStatus, Scope, principal_for
from everstate.domain import Conflict, Event, LLMError, Memory, Provenance
from everstate.domain.checkpoint import (
    CHECKPOINT_KIND, SKEW_SECONDS, Checkpoint, checkpoint_id, claim, commit, release,
)
from everstate.ports import LLMResponse

from .conftest import make_settings

pytestmark = pytest.mark.asyncio
TENANT, ACTOR, SESSION = "example", "ada", "chat-1"
USER = Scope.parse("user:ada")
TEXT = "My favorite language is Python."


async def end(es, session=SESSION):
    return await es.end_session(TENANT, ACTOR, session, target=USER)


class Reply:
    """A model that returns a fixed text (to simulate malformed output)."""

    def __init__(self, text: str) -> None:
        self.text, self.model_id = text, "scripted"

    async def generate(self, request):
        return LLMResponse(text=self.text, model_id=self.model_id)


# ---------------------------------------------------------------- 1. interrupted deletion
@pytest.mark.parametrize("step", ["events", "index", "store"])
async def test_forget_retry_completes_after_any_interrupted_step(es, step):
    user = MemoryService(es, principal_for("ada@example.com"))
    await user.observe(TEXT, session=SESSION)
    (proposal,) = (await user.consolidate([SESSION])).proposals
    (v1,) = await user.promote([proposal.id])
    v2, _ = await user.remember(scope=user.principal.user_scope, key=v1.key, content="Ada now prefers Rust.")
    target = {"events": es.rt.events, "index": es.rt.index, "store": es.rt.store}[step]
    real = target.delete
    calls = {"n": 0}

    async def failing_once(tenant, ids):
        calls["n"] += 1
        if step != "store" or calls["n"] == 2:        # store: fail on the requested rows, after older versions
            raise RuntimeError(f"{step} down")
        return await real(tenant, ids)

    with patch.object(target, "delete", side_effect=failing_once):
        with pytest.raises(RuntimeError):
            await user.forget([v2.id])
    assert await es.rt.store.get_many(user.tenant, [v2.id]), "the requested row must survive a failed attempt"
    receipt = await user.forget([v2.id])
    assert receipt.planes["store"] >= 1
    assert await es.rt.store.get_many(user.tenant, [v1.id, v2.id]) == []
    assert await user.session_events(SESSION) == []
    assert not (await user.recall("favorite language")).memories


async def test_forget_removes_older_versions_even_if_the_supersedes_chain_is_broken(es):
    versions = [await es.remember(TENANT, ACTOR, scope=USER, key="editor", content=f"Ada uses editor {i}.")
                for i in range(3)]
    await es.rt.store.delete(TENANT, [versions[1].id])          # an earlier interrupted cleanup broke the chain
    receipt = await es.forget(TENANT, ACTOR, [versions[2].id])
    assert set(receipt.memory_ids) == {versions[0].id, versions[2].id}
    assert await es.rt.store.find(TENANT, key="editor", limit=10) == []


async def test_forgetting_an_old_version_keeps_newer_ones(es):
    v1 = await es.remember(TENANT, ACTOR, scope=USER, key="editor", content="Ada uses Vim.")
    v2 = await es.remember(TENANT, ACTOR, scope=USER, key="editor", content="Ada uses Zed.")
    await es.forget(TENANT, ACTOR, [v1.id])
    assert [m.id for m in await es.rt.store.find(TENANT, key="editor", limit=10)] == [v2.id]


# ---------------------------------------------------------------- 2. cache validity
async def test_cached_recall_never_serves_a_deleted_memory_when_invalidation_fails(es):
    m = await es.remember(TENANT, ACTOR, scope=USER, key="lang", content=TEXT)
    assert (await es.recall(TENANT, TEXT, scopes=[USER])).memories          # cached

    async def lost_bump(tenant_id):
        es.rt.invalidation_failures += 1
        return False

    with patch.object(es.rt, "bump_generation", side_effect=lost_bump):
        await es.forget(TENANT, ACTOR, [m.id])
    result = await es.recall(TENANT, TEXT, scopes=[USER])
    assert not result.memories and not result.cache_hit


async def test_cached_recall_is_revalidated_after_supersession_without_invalidation(es):
    await es.remember(TENANT, ACTOR, scope=USER, key="lang", content=TEXT)
    assert (await es.recall(TENANT, TEXT, scopes=[USER])).memories
    async def lost_bump(tenant_id):
        return False

    with patch.object(es.rt, "bump_generation", side_effect=lost_bump):
        await es.remember(TENANT, ACTOR, scope=USER, key="lang", content="My favorite language is Python 3.")
    result = await es.recall(TENANT, TEXT, scopes=[USER])
    assert [m.memory.content for m in result.memories] == ["My favorite language is Python 3."]


async def test_valid_cache_hits_are_still_served(es):
    await es.remember(TENANT, ACTOR, scope=USER, key="lang", content=TEXT)
    await es.recall(TENANT, TEXT, scopes=[USER])
    assert (await es.recall(TENANT, TEXT, scopes=[USER])).cache_hit


async def test_cache_entry_ttl_is_capped_by_the_earliest_expiry(es):
    scope = Scope.parse("session:chat-1")
    es.rt.settings.recall.session_ttl_seconds = 5
    await es.remember(TENANT, ACTOR, scope=scope, key="draft", content=TEXT)
    result = await es.recall(TENANT, TEXT, scopes=[scope], use_cache=False)
    assert 1 <= es._cache_ttl(result) <= 5 < es.rt.settings.recall.cache_ttl_seconds


async def test_generation_bump_retries_and_reports_failures():
    es = Everstate.from_settings(make_settings("local"))
    real, calls = es.rt.cache.inner.set, {"n": 0}

    async def flaky(key, value, *, ttl_seconds=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("blip")
        return await real(key, value, ttl_seconds=ttl_seconds)

    with patch.object(es.rt.cache.inner, "set", side_effect=flaky):
        assert await es.rt.bump_generation(TENANT) is True                  # recovered on retry

    async def down(key, value, *, ttl_seconds=None):
        raise ConnectionError("down")

    with patch.object(es.rt.cache.inner, "set", side_effect=down):
        assert await es.rt.bump_generation(TENANT) is False
    assert (await es.health())["cache_invalidation_failures"] == 1


# ---------------------------------------------------------------- 3. malformed model output
@pytest.mark.parametrize("reply", ['{"memories":[', '[]', '{"facts": []}', '{"memories": "none"}', "not json at all"])
async def test_malformed_model_output_fails_and_keeps_events_for_retry(es, reply):
    await es.observe(TENANT, ACTOR, TEXT, session_id=SESSION)
    with patch.object(es.rt.llm, "inner", Reply(reply)):
        with pytest.raises(LLMError):
            await end(es)
    assert [p.key for p in (await end(es)).proposals] == ["favorite_language"]


async def test_non_object_candidates_are_rejected_with_a_reason(es):
    await es.observe(TENANT, ACTOR, TEXT, session_id=SESSION)
    with patch.object(es.rt.llm, "inner", Reply('{"memories": ["just a string", 3]}')):
        state = await end(es)
    assert state.proposals == [] and [r["reason"] for r in state.rejected] == ["candidate is not an object"] * 2


async def test_failure_after_extraction_does_not_advance_the_checkpoint(es):
    await es.observe(TENANT, ACTOR, TEXT, session_id=SESSION)
    with patch.object(es, "remember_many", side_effect=RuntimeError("store down")):
        with pytest.raises(RuntimeError):
            await end(es)
    assert [p.key for p in (await end(es)).proposals] == ["favorite_language"]


# ---------------------------------------------------------------- 4. leases
async def test_a_held_lease_refuses_a_second_run_and_survives_it(es):
    await es.observe(TENANT, ACTOR, TEXT, session_id=SESSION)
    ident = checkpoint_id(ACTOR, SESSION)
    await es.rt.directory.update(TENANT, CHECKPOINT_KIND, ident,
                                 lambda d: claim(d, session_id=SESSION, actor=ACTOR, token="other", lease_seconds=60))
    with pytest.raises(Conflict):
        await end(es)
    doc = await es.rt.directory.get(TENANT, CHECKPOINT_KIND, ident)
    assert doc["lease"]["token"] == "other", "the refused run must not release someone else's lease"


async def test_an_expired_lease_is_taken_over(es):
    await es.observe(TENANT, ACTOR, TEXT, session_id=SESSION)
    await es.rt.directory.update(TENANT, CHECKPOINT_KIND, checkpoint_id(ACTOR, SESSION),
                                 lambda d: claim(d, session_id=SESSION, actor=ACTOR, token="crashed",
                                                 lease_seconds=60, now=time.time() - 120))
    assert [p.key for p in (await end(es)).proposals] == ["favorite_language"]


async def test_a_conflict_on_one_session_releases_the_others(es):
    await es.observe(TENANT, ACTOR, TEXT, session_id="a")
    await es.observe(TENANT, ACTOR, "My name is Ada.", session_id="b")
    await es.rt.directory.update(TENANT, CHECKPOINT_KIND, checkpoint_id(ACTOR, "b"),
                                 lambda d: claim(d, session_id="b", actor=ACTOR, token="other", lease_seconds=60))
    with pytest.raises(Conflict):
        await es.consolidate(TENANT, ACTOR, target=USER, session_ids=["a", "b"])
    assert [p.key for p in (await end(es, "a")).proposals] == ["favorite_language"]   # "a" was released


async def test_concurrent_consolidation_across_engine_replicas(profile):
    """Two engine instances on the same backend (two service replicas) end the same session."""
    if profile != "redis":
        pytest.skip("in-process engines do not share state; covered for one engine by the review tests")
    settings = make_settings(profile)
    first, second = Everstate.from_settings(settings), Everstate.from_settings(settings.model_copy(deep=True))
    try:
        await first.observe(TENANT, ACTOR, TEXT, session_id=SESSION)
        results = await asyncio.gather(end(first), end(second), return_exceptions=True)
        assert all(not isinstance(r, BaseException) or isinstance(r, Conflict) for r in results), results
        assert len(await first.proposals(TENANT, scopes=[USER])) == 1
    finally:
        await first.aclose()
        await second.aclose()


async def test_lease_rules_are_pure_and_strict():
    doc = claim(None, session_id="s", actor="a", token="t1", lease_seconds=10, now=100.0)
    assert doc["lease"] == {"token": "t1", "expires_at": 110.0}
    with pytest.raises(Conflict):
        claim(doc, session_id="s", actor="a", token="t2", lease_seconds=10, now=105.0)
    assert claim(doc, session_id="s", actor="a", token="t2", lease_seconds=10, now=111.0)["lease"]["token"] == "t2"
    with pytest.raises(Conflict):
        commit(doc, token="t2", checkpoint=Checkpoint("s"))        # lost the lease: never advance
    assert commit(doc, token="t1", checkpoint=Checkpoint("s", 5.0, {"e": 5.0}))["cursor_ts"] == 5.0
    assert release(doc, token="t2")["lease"]["token"] == "t1"     # releasing needs the matching token
    assert release(doc, token="t1")["lease"] is None


# ---------------------------------------------------------------- 5. the event cursor
def _event(ident: str, ts: float) -> Event:
    return Event(tenant_id=TENANT, kind="observation", actor=ACTOR, session_id=SESSION, id=ident, ts=ts,
                 payload={"text": TEXT})


async def test_checkpoint_cursor_orders_by_ts_then_id_and_trims_its_window():
    cp = Checkpoint(SESSION)
    events = [_event("b", 10.0), _event("a", 10.0), _event("c", 9.0)]
    assert [e.id for e in cp.select(events, 2)] == ["c", "a"]
    cp = cp.advance(cp.select(events, 2))
    assert cp.cursor_ts == 10.0 and set(cp.recent) == {"c", "a"}
    assert [e.id for e in cp.select(events, 5)] == ["b"]
    later = cp.advance([_event("z", 10.0 + SKEW_SECONDS + 1)])
    assert set(later.recent) == {"z"}, "ids older than the skew window are dropped"


async def test_equal_timestamps_make_forward_progress_on_every_backend(es):
    es.rt.settings.retention.consolidation_event_limit = 1
    ts, expected = time.time() - 5, set()
    for text in [TEXT, "My name is Ada.", "My timezone is UTC."]:
        e = Event(tenant_id=TENANT, actor=ACTOR, session_id=SESSION, kind="observation", payload={"text": text}, ts=ts)
        expected.add(e.id)
        await es.rt.events.append(e)
    processed = []
    for _ in range(4):
        processed += [e.id for e in (await end(es)).events]
    assert sorted(processed) == sorted(expected)


async def test_late_event_with_slightly_older_timestamp_is_processed_once(es):
    now = time.time()
    await es.rt.events.append(_event("evt_first", now))
    assert len((await end(es)).events) == 1
    await es.rt.events.append(_event("evt_late", now - SKEW_SECONDS / 2))   # clock skew between replicas
    assert [e.id for e in (await end(es)).events] == ["evt_late"]
    assert (await end(es)).events == []


async def test_forget_session_resets_its_checkpoint(es):
    user = MemoryService(es, principal_for("ada@example.com"))
    await user.observe(TEXT, session=SESSION)
    await user.consolidate([SESSION])
    ident = checkpoint_id(user.email, user.principal.session_key(SESSION))
    assert await es.rt.directory.get(user.tenant, CHECKPOINT_KIND, ident)
    await user.forget_session(SESSION)
    assert await es.rt.directory.get(user.tenant, CHECKPOINT_KIND, ident) is None


# ---------------------------------------------------------------- partial batch failure
async def test_a_failed_slot_does_not_strand_the_committed_ones(es):
    batch = [Memory(tenant_id=TENANT, scope=USER, kind=MemoryKind.FACT, key=k, content=c,
                    provenance=Provenance("test", ACTOR))
             for k, c in [("pet", "Ada has a cat named Pixel."), ("broken", "This write fails."),
                          ("city", "Ada lives in Lisbon.")]]
    await es.recall(TENANT, "Ada cat Pixel", scopes=[USER])                  # warm a cache entry
    real = es.rt.store.write_versioned

    async def flaky(memory, *, expect=None):
        if memory.key == "broken":
            raise RuntimeError("slot failed")
        return await real(memory, expect=expect)

    with patch.object(es.rt.store, "write_versioned", side_effect=flaky):
        with pytest.raises(RuntimeError, match="slot failed"):
            await es.remember_many(TENANT, ACTOR, batch)
    hits = {sm.memory.key for sm in (await es.recall(TENANT, "Ada cat Pixel Lisbon", scopes=[USER])).memories}
    assert {"pet", "city"} <= hits, "committed slots must be indexed and the cache invalidated"
    written = {e.payload["key"] for e in await es.rt.events.read(TENANT, kinds=["memory.written"])}
    assert written == {"pet", "city"}


async def test_a_lost_audit_event_does_not_fail_a_committed_write(es):
    real = es.rt.events.append

    async def no_written_events(event):
        if event.kind == "memory.written":
            raise RuntimeError("event log down")
        return await real(event)

    with patch.object(es.rt.events, "append", side_effect=no_written_events):
        m = await es.remember(TENANT, ACTOR, scope=USER, key="pet", content="Ada has a cat named Pixel.")
    assert (await es.rt.store.get_many(TENANT, [m.id]))[0].status is MemoryStatus.ACTIVE
