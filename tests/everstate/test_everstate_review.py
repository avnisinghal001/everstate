"""Regression cases for avnisinghal001/everstate at 41b4df0.

Place in tests/everstate/ and run
    python -m pytest -q tests/everstate/test_everstate_review.py
These are desired-behavior assertions, expected to fail on the reviewed revision.
They use isolated in-memory engines, synthetic data and no external services.
"""

import asyncio
import time
from unittest.mock import patch

import pytest
import pytest_asyncio

from everstate import Everstate, MemoryService, Scope, Settings, principal_for
from everstate.domain import Conflict, Event, LLMError, NotFound
from everstate.ports import LLMResponse

pytestmark = pytest.mark.asyncio
TENANT, ACTOR, SESSION = "example", "ada", "chat-1"
USER = Scope.parse("user:ada")
TEXT = "My favorite language is Python."


@pytest_asyncio.fixture
async def engine():
    async with Everstate.from_settings(Settings(profile="local")) as instance:
        yield instance


async def end(engine):
    return await engine.end_session(TENANT, ACTOR, SESSION, target=USER)


async def test_warm_cache_obeys_session_expiry(engine):
    scope = Scope.parse("session:chat-1")
    engine.rt.settings.recall.session_ttl_seconds = 1
    await engine.remember(TENANT, ACTOR, scope=scope, key="lang", content=TEXT)
    first = await engine.recall(TENANT, TEXT, scopes=[scope])
    assert len(first.memories) == 1
    await asyncio.sleep(1.1)
    cached = await engine.recall(TENANT, TEXT, scopes=[scope])
    fresh = await engine.recall(TENANT, TEXT, scopes=[scope], use_cache=False)
    assert not fresh.memories
    assert not cached.memories, "The cached result retained an expired memory"


async def test_invalid_model_reply_preserves_events_for_retry(engine):
    class TruncatedModel:
        model_id = "truncated"

        async def generate(self, request):
            return LLMResponse(text='{"memories":[', model_id=self.model_id)

    await engine.observe(TENANT, ACTOR, TEXT, session_id=SESSION)
    with patch.object(engine.rt.llm, "inner", TruncatedModel()):
        try:
            await end(engine)
        except LLMError:
            pass  # Explicit failure is fine if a subsequent retry can recover.
    retry = await end(engine)
    assert [p.key for p in retry.proposals] == ["favorite_language"], (
        "A healthy retry skipped the original observation"
    )


async def test_concurrent_ends_create_one_proposal(engine):
    await engine.observe(TENANT, ACTOR, TEXT, session_id=SESSION)
    results = await asyncio.gather(end(engine), end(engine), return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException) and not isinstance(result, Conflict):
            raise result
    rows = await engine.proposals(TENANT, scopes=[USER])
    assert len(rows) == 1, "Two simultaneous ends must leave one pending proposal"


async def test_forget_can_recover_from_event_store_interruption(engine):
    user = MemoryService(engine, principal_for("ada@example.com"))
    await user.observe(TEXT, session=SESSION)
    state = await user.consolidate([SESSION])
    mid = state.proposals[0].id
    await user.promote([mid])
    with patch.object(engine.rt.events, "delete", side_effect=RuntimeError("event store down")):
        try:
            await user.forget([mid])
        except RuntimeError as exc:
            assert "event store down" in str(exc)
    try:
        await user.forget([mid])
    except NotFound:
        pass  # An already completed deletion is acceptable if the source is gone.
    assert not await user.session_events(SESSION), "Retry left the source observation behind"
    assert not await engine.rt.store.get_many(user.tenant, [mid])


async def test_equal_timestamps_across_batches_make_forward_progress(engine):
    # Shrink the limit to exercise the same boundary without 2,001 observations.
    engine.rt.settings.retention.consolidation_event_limit = 1
    ts = time.time() - 5
    expected = set()
    for text in [TEXT, "My name is Ada.", "My timezone is UTC."]:
        event = Event(tenant_id=TENANT, actor=ACTOR, session_id=SESSION,
                      kind="observation", payload={"text": text}, ts=ts)
        expected.add(event.id)
        await engine.rt.events.append(event)
    processed = []
    for _ in range(4):
        state = await end(engine)
        processed.extend(e.id for e in state.events)
    assert set(processed) == expected, "An observation was skipped at the batch boundary"
    assert len(processed) == len(expected), "An observation was processed repeatedly"
