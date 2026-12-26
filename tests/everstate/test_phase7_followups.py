"""Edge cases around the Phase 7 review findings (test_everstate_phase7_review.py), on every
available backend: cached explanations, honest deletion receipts, retired team/agent ids,
and session pending counts that follow the consolidation checkpoint."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest

from everstate import MemoryKind, MemoryService, Scope, ServiceConfig, principal_for
from everstate.domain import AGENT, TEAM, Conflict, Forbidden

pytestmark = pytest.mark.asyncio
ORG, USER = Scope.parse("org:acme"), Scope.parse("user:ada")
QUERY = "can I deploy to production on Friday"


async def _lost_bump(tenant_id):
    return False


async def _conflict_pair(es):
    await es.remember("acme", "ada", scope=ORG, key="deploy_day", kind=MemoryKind.GUARDRAIL,
                      content="Never deploy to production on Fridays.")
    return await es.remember("acme", "ada", scope=USER, key="deploy_day", kind=MemoryKind.PREFERENCE,
                             content="Ada likes to deploy to production on Fridays.")


# ---------------------------------------------------------------- 1. cached explanations
async def test_superseded_suppressed_memory_invalidates_the_cached_explanation(es):
    await _conflict_pair(es)
    first = await es.recall("acme", QUERY, scopes=[ORG, USER])
    assert first.suppressed
    with patch.object(es.rt, "bump_generation", side_effect=_lost_bump):
        await es.remember("acme", "ada", scope=USER, key="deploy_day", kind=MemoryKind.PREFERENCE,
                          content="Ada now avoids production deploys on Fridays.")
    cached = await es.recall("acme", QUERY, scopes=[ORG, USER])
    assert not cached.cache_hit
    assert [s.memory.content for s in cached.suppressed] == ["Ada now avoids production deploys on Fridays."]


async def test_cached_explanation_is_served_while_it_is_still_true(es):
    await _conflict_pair(es)
    await es.recall("acme", QUERY, scopes=[ORG, USER])
    again = await es.recall("acme", QUERY, scopes=[ORG, USER])
    assert again.cache_hit and again.suppressed


# ---------------------------------------------------------------- 2. honest receipts
async def test_a_clean_deletion_reports_every_plane_complete(es):
    row = await es.remember("acme", "ada", scope=USER, key="tone", content="Ada prefers a concise tone.")
    receipt = await es.forget("acme", "ada", [row.id])
    assert receipt.complete and receipt.incomplete == () and receipt.planes["recall_cache"] == 1


async def test_unreachable_embedding_cache_is_reported_not_counted_as_zero(es):
    row = await es.remember("acme", "ada", scope=USER, key="tone", content="Ada prefers a concise tone.")
    cache = es.rt.cache

    async def down(*keys):
        raise ConnectionError("cache down")

    with patch.object(cache.inner, "delete", side_effect=down):
        receipt = await es.forget("acme", "ada", [row.id])
    assert "embedding_cache" in receipt.incomplete and receipt.planes["embedding_cache"] == 0
    assert receipt.planes["store"] == 1                      # the memory itself is gone regardless
    assert not await es.rt.store.get_many("acme", [row.id])
    tombstone = (await es.rt.events.read("acme", kinds=["forget"]))[-1]
    assert tombstone.payload["incomplete"] == ["embedding_cache"]


async def test_failed_invalidation_is_reported_and_the_memory_still_never_served(es):
    row = await es.remember("acme", "ada", scope=USER, key="tone", content="Ada prefers a concise tone.")
    assert (await es.recall("acme", "concise tone", scopes=[USER])).memories
    with patch.object(es.rt, "bump_generation", side_effect=_lost_bump):
        receipt = await es.forget("acme", "ada", [row.id])
    assert receipt.incomplete == ("recall_cache",) and receipt.planes["recall_cache"] == 0
    assert not (await es.recall("acme", "concise tone", scopes=[USER])).memories


# ---------------------------------------------------------------- 3/4. retired team and agent ids
def _svc(es, email="ada@acme.com", admins=()):
    return MemoryService(es, principal_for(email, org_domains=["acme.com"], admins=admins),
                         ServiceConfig(org_domains=frozenset({"acme.com"})))


@pytest.mark.parametrize("level", ["team", "agent"])
async def test_deleted_ids_are_retired_and_their_memories_stay_isolated(es, level):
    ada, boss = _svc(es), _svc(es, "boss@acme.com", admins=["boss@acme.com"])
    create = ada.create_team if level == "team" else ada.register_agent
    remove = ada.delete_team if level == "team" else ada.delete_agent
    await create("archive")
    scope = ada.scope(level, "archive")
    old, _ = await ada.remember(scope=scope, key="tone", content="Use a concise tone.")
    assert await remove("archive") is True
    # the record is gone from listings and grants nothing any more
    listed = await (ada.teams() if level == "team" else ada.agents())
    assert "archive" not in [x.id for x in listed]
    with pytest.raises(Forbidden):
        await ada.remember(scope=scope, key="other", content="Write after deletion.")
    with pytest.raises(Forbidden):
        await ada.memories(scopes=[scope])
    # the id cannot be reused, by the same person or anyone else
    with pytest.raises(Conflict, match="cannot be reused"):
        await create("archive")
    with pytest.raises(Conflict, match="cannot be reused"):
        await (boss.create_team if level == "team" else boss.register_agent)("archive")
    # existing data is preserved: a tenant admin can still find and delete it
    assert [m.id for m in await boss.memories(scopes=[scope], statuses=None)] == [old.id]
    await boss.forget([old.id])
    with pytest.raises(Forbidden):                            # the former admin holds no rights any more
        await remove("archive")
    assert await (boss.delete_team if level == "team" else boss.delete_agent)("archive") is False   # no-op


@pytest.mark.parametrize("kind", [TEAM, AGENT])
async def test_concurrent_delete_and_recreate_never_reattach(es, kind):
    ada = _svc(es)
    create = ada.create_team if kind == TEAM else ada.register_agent
    remove = ada.delete_team if kind == TEAM else ada.delete_agent
    await create("race")
    results = await asyncio.gather(remove("race"), create("race"), create("race"), return_exceptions=True)
    unexpected = [r for r in results if isinstance(r, BaseException) and not isinstance(r, Conflict)]
    assert not unexpected, unexpected
    doc = await es.rt.directory.get(ada.tenant, kind, "race")
    assert doc is not None and doc.get("retired") is True    # whatever the interleaving, the id ends retired
    with pytest.raises(Conflict):
        await create("race")


# ---------------------------------------------------------------- 5. pending counts
async def test_pending_count_follows_the_checkpoint_through_partial_runs(es):
    svc = MemoryService(es, principal_for("ada@example.com"))
    es.rt.settings.retention.consolidation_event_limit = 2
    for text in ["My name is Ada.", "My timezone is UTC", "I prefer tea.", "My favorite language is Go."]:
        await svc.observe(text, session="s")
    counts = []
    for _ in range(3):
        counts.append(next(s for s in await svc.sessions() if s["session_id"] == "s")["pending_events"])
        await svc.consolidate(["s"])
    assert counts == [4, 2, 0]
    await svc.observe("Always run tests first.", session="s")
    assert (await svc.sessions())[0]["pending_events"] == 1
