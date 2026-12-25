"""Local correctness checks for Everstate 4354344.

Place in tests/everstate/ and run with pytest. The existing es fixture selects
the in-process and Redis backends. No production services or data are needed.
"""
from unittest.mock import patch

import pytest

from everstate import MemoryKind, MemoryService, Scope, principal_for
from everstate.domain import Conflict

pytestmark = pytest.mark.asyncio


async def test_forgotten_suppressed_memory_leaves_recall_explanation(es):
    org, user = Scope.parse("org:acme"), Scope.parse("user:ada")
    await es.remember("acme", "ada", scope=org, key="deploy_day",
                      kind=MemoryKind.GUARDRAIL, content="Never deploy to production on Fridays.")
    old = await es.remember("acme", "ada", scope=user, key="deploy_day",
                            kind=MemoryKind.PREFERENCE, content="Ada likes to deploy to production on Fridays.")

    async def recall(use_cache):
        return await es.recall("acme", "can I deploy to production on Friday",
                               scopes=[org, user], use_cache=use_cache)

    assert (await recall(True)).memories
    assert [s.memory.id for s in (await recall(True)).suppressed] == [old.id]
    with patch.object(es.rt, "bump_generation", return_value=False):
        await es.forget("acme", "ada", [old.id])
    assert not await es.rt.store.get_many("acme", [old.id])
    cached, fresh = await recall(True), await recall(False)
    assert [x.memory.id for x in cached.memories] == [x.memory.id for x in fresh.memories]
    assert not fresh.suppressed
    assert not cached.suppressed, "Deleted content survived in the cached explanation"


async def test_receipt_does_not_claim_failed_recall_invalidation(es):
    row = await es.remember("acme", "ada", scope=Scope.parse("user:ada"), key="tone",
                            content="Ada prefers a concise writing tone.")
    with patch.object(es.rt, "bump_generation", return_value=False):
        receipt = await es.forget("acme", "ada", [row.id])
    assert receipt.planes.get("recall_cache") != 1, "The generation change failed"


async def test_session_pending_count_matches_next_batch(es):
    svc = MemoryService(es, principal_for("ada@example.com"))
    es.rt.settings.retention.consolidation_event_limit = 1
    await svc.observe("My favorite language is Python.", session="batch")
    await svc.observe("I prefer tea.", session="batch")
    first = await svc.consolidate(["batch"])
    assert len(first.events) == 1
    session = next(s for s in await svc.sessions() if s["session_id"] == "batch")
    second = await svc.consolidate(["batch"])
    assert len(second.events) == 1
    assert session["pending_events"] == 1, "The dashboard showed consolidated while one event remained"
    assert (await svc.sessions())[0]["pending_events"] == 0


@pytest.mark.parametrize("level", ["team", "agent"])
async def test_recreating_scope_does_not_reattach_old_memories(es, level):
    """Accept a clean new scope or an explicit conflict. Keep approved and pending data separate."""
    svc = MemoryService(es, principal_for("ada@example.com"))
    create = svc.create_team if level == "team" else svc.register_agent
    remove = svc.delete_team if level == "team" else svc.delete_agent
    ident = "archive"
    await create(ident)
    scope = svc.scope(level, ident)
    approved, _ = await svc.remember(scope=scope, key="tone", content="Use a concise tone.")
    await svc.promote([approved.id])
    pending, _ = await svc.remember(scope=scope, key="lang", content="I prefer Python.")
    old_ids = {approved.id, pending.id}
    assert old_ids <= {m.id for m in await svc.memories(scopes=[scope])}
    try:
        await remove(ident)
        await create(ident)
    except Conflict:
        return
    visible = await svc.memories(scopes=[svc.scope(level, ident)])
    assert old_ids.isdisjoint(m.id for m in visible), "A recreated scope inherited previous records"
