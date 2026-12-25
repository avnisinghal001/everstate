"""Adapter contract kit: prove a custom adapter honours its port.

Every built-in adapter passes these checks (tests/everstate/test_contracts.py). Run them
against your own adapter before registering it:

    import asyncio
    from everstate.testing import check_store, check_index, check_cache, check_events

    asyncio.run(check_store(MyStore()))
    asyncio.run(check_store_concurrency(MyStore()))
    asyncio.run(check_index(MyIndex(dimensions=8)))
    asyncio.run(check_directory(MyDirectory()))

Each check raises AssertionError with a precise message on the first violation.
They use unique tenant ids, so they are safe to run against a shared dev backend.
"""

from __future__ import annotations

import asyncio
import time
import uuid

from everstate.domain import Conflict, Event, Memory, MemoryKind, MemoryStatus, Provenance, Scope
from everstate.ports import Cache, Directory, EventLog, IndexEntry, MemoryStore, VectorIndex
from everstate.vectors import normalize


def _tenant() -> str:
    return f"contract-{uuid.uuid4().hex[:10]}"


def _embedding(dimensions: int) -> list[float]:
    return [0.1, 0.2, 0.3] + [0.0] * max(0, dimensions - 3) if dimensions >= 3 else [0.1] * dimensions


def _memory(tenant: str, key: str, content: str, *, scope: str = "user:u1", status=MemoryStatus.ACTIVE,
            expires_at: float | None = None, updated_at: float | None = None, dimensions: int = 3) -> Memory:
    m = Memory(tenant_id=tenant, scope=Scope.parse(scope), kind=MemoryKind.FACT, key=key, content=content,
               provenance=Provenance("contract", "tester"), status=status, embedding=_embedding(dimensions),
               expires_at=expires_at)
    return m.evolve(updated_at=updated_at) if updated_at else m


async def check_store(store: MemoryStore, *, dimensions: int = 3) -> None:
    """MemoryStore contract.

    1. put/get round-trips every field (embedding included) and preserves id order
    2. tenants are isolated for get_many, find and delete
    3. find filters by scope, status, kind and key, newest first, honours limit
    4. put with an existing id replaces the row (status changes are visible)
    5. expired rows (expires_at in the past) are never returned
    6. delete returns the number of rows that actually existed
    """
    t, other = _tenant(), _tenant()
    a = _memory(t, "k1", "alpha", updated_at=time.time() - 10, dimensions=dimensions)
    b = _memory(t, "k2", "beta", scope="org:o1", dimensions=dimensions)
    c = _memory(t, "k1", "gamma", status=MemoryStatus.PROPOSED, dimensions=dimensions)
    await store.put_many([a, b, c])
    await store.put(_memory(other, "k1", "foreign", dimensions=dimensions))

    got = await store.get_many(t, [b.id, a.id])
    assert [m.id for m in got] == [b.id, a.id], "get_many must preserve requested id order"
    assert got[1].content == "alpha" and got[1].embedding is not None, "fields must round-trip"
    assert all(abs(x - y) < 1e-6 for x, y in zip(got[1].embedding, [0.1, 0.2, 0.3])), \
        "embedding must round-trip (float32 precision is fine)"
    assert got[1].scope == a.scope and got[1].provenance.actor == "tester"

    assert await store.get_many(other, [a.id]) == [], "tenant isolation violated on get_many"
    assert {m.id for m in await store.find(other)} .isdisjoint({a.id, b.id, c.id}), "tenant isolation violated on find"

    found = await store.find(t, key="k1", statuses=[MemoryStatus.ACTIVE])
    assert [m.id for m in found] == [a.id], "find must filter by key and status"
    assert [m.id for m in await store.find(t, scopes=[Scope.parse("org:o1")])] == [b.id], "find must filter by scope"
    newest = await store.find(t, limit=1)
    assert len(newest) == 1 and newest[0].id in {b.id, c.id}, "find must return newest first and honour limit"

    await store.put(a.evolve(status=MemoryStatus.SUPERSEDED))
    (a2,) = await store.get_many(t, [a.id])
    assert a2.status is MemoryStatus.SUPERSEDED, "put with existing id must replace the row"

    gone = _memory(t, "k3", "expired", expires_at=time.time() - 1, dimensions=dimensions)
    await store.put(gone)
    assert await store.get_many(t, [gone.id]) == [], "expired rows must not be returned"

    assert await store.delete(other, [a.id]) == 0, "tenant isolation violated on delete"
    assert await store.delete(t, [a.id, "missing-id"]) == 1, "delete must count only existing rows"
    assert await store.get_many(t, [a.id]) == []


async def check_index(index: VectorIndex) -> None:
    """VectorIndex contract (skipped parts for colocated indexes, which the store feeds).

    1. search returns hits sorted by similarity (cosine, in [-1, 1]) with the nearest first
    2. scope_keys and kinds filters are applied before ranking
    3. tenants are isolated
    4. delete removes vectors from results; upsert of an existing id replaces it
    5. entries with expires_at in the past are not returned
    """
    if index.colocated:
        return
    await index.ensure()
    d = index.dimensions
    t, other = _tenant(), _tenant()

    def vec(i: int) -> list[float]:
        v = [0.0] * d
        v[i % d] = 1.0
        v[(i + 1) % d] = 0.3
        return normalize(v)

    await index.upsert(t, [IndexEntry("a", vec(0), "user:u1", "fact"), IndexEntry("b", vec(2), "user:u1", "fact"),
                           IndexEntry("c", vec(0), "org:o1", "guardrail")])
    await index.upsert(other, [IndexEntry("z", vec(0), "user:u1", "fact")])

    hits = await index.search(t, vec(0), k=3)
    assert hits and hits[0].memory_id in {"a", "c"} and hits[0].similarity > 0.95, "nearest neighbour must rank first"
    assert all(h1.similarity >= h2.similarity for h1, h2 in zip(hits, hits[1:])), "hits must be sorted"
    assert "z" not in {h.memory_id for h in hits}, "tenant isolation violated on search"
    assert {h.memory_id for h in await index.search(t, vec(0), k=3, scope_keys=["org:o1"])} == {"c"}, "scope filter"
    assert {h.memory_id for h in await index.search(t, vec(0), k=3, kinds=["fact"])} <= {"a", "b"}, "kind filter"

    await index.upsert(t, [IndexEntry("a", vec(2), "user:u1", "fact")])
    top = await index.search(t, vec(2), k=1, scope_keys=["user:u1"])
    assert top and top[0].memory_id in {"a", "b"}, "upsert must replace the vector"

    await index.delete(t, ["a"])
    assert "a" not in {h.memory_id for h in await index.search(t, vec(2), k=5)}, "deleted vectors must not return"

    await index.upsert(t, [IndexEntry("old", vec(4), "user:u1", "fact", expires_at=time.time() - 1)])
    assert "old" not in {h.memory_id for h in await index.search(t, vec(4), k=5)}, "expired entries must not return"


async def check_cache(cache: Cache) -> None:
    """Cache contract: get/set/delete/incr with TTL; missing keys return None."""
    k = f"contract:{uuid.uuid4().hex}"
    assert await cache.get(k) is None
    await cache.set(k, b"v1")
    assert await cache.get(k) == b"v1"
    await cache.set(k, b"v2", ttl_seconds=60)
    assert await cache.get(k) == b"v2"
    assert await cache.get_many([k, k + ":missing"]) == [b"v2", None], "get_many must preserve order"
    assert await cache.delete(k) == 1 and await cache.get(k) is None
    assert await cache.incr(k + ":n") == 1 and await cache.incr(k + ":n") == 2


async def check_events(log: EventLog) -> None:
    """EventLog contract.

    1. append-only, tenant-isolated, ordered by (ts, id): ties on equal timestamps are broken
       by id, and the order does not depend on append order
    2. filters: kind, since_ts (exclusive), session_id, actor
    3. limit keeps the oldest matches, or the newest with newest=True (still chronological)
    4. expired events (expires_at in the past) are never returned
    5. delete removes by id, is tenant-isolated and returns how many existed
    """
    t, other = _tenant(), _tenant()
    now = time.time()
    e1 = Event(tenant_id=t, kind="observation", actor="a", payload={"text": "one"}, session_id="s1", ts=now - 5)
    e2 = Event(tenant_id=t, kind="recall", actor="a", payload={}, ts=now - 4)
    e3 = Event(tenant_id=t, kind="observation", actor="b", payload={"text": "three"}, session_id="s1", ts=now - 3)
    e4 = Event(tenant_id=t, kind="observation", actor="a", payload={"text": "four"}, session_id="s2", ts=now - 2)
    gone = Event(tenant_id=t, kind="observation", actor="a", payload={"text": "old"}, ts=now - 1, expires_at=now - 0.5)
    for e in (e1, e2, e3, e4, gone):
        await log.append(e)
    await log.append(Event(tenant_id=other, kind="observation", actor="a", payload={}, session_id="s1"))

    obs = await log.read(t, kinds=["observation"])
    assert [e.id for e in obs] == [e1.id, e3.id, e4.id], "read must filter by kind, oldest first, skip expired"
    assert [e.id for e in await log.read(t, since_ts=e1.ts)] == [e2.id, e3.id, e4.id], "since_ts is exclusive"
    assert [e.id for e in await log.read(t, session_id="s1")] == [e1.id, e3.id], "session filter"
    assert [e.id for e in await log.read(t, actor="a", kinds=["observation"])] == [e1.id, e4.id], "actor filter"
    assert [e.id for e in await log.read(t, session_id="s1", actor="a")] == [e1.id], "filters combine"
    assert [e.id for e in await log.read(t, limit=2)] == [e1.id, e2.id], "limit keeps the oldest by default"
    assert [e.id for e in await log.read(t, limit=2, newest=True)] == [e3.id, e4.id], "newest=True keeps the newest"
    assert all(e.tenant_id == t for e in await log.read(t)), "tenant isolation violated on read"
    assert obs[0].payload == {"text": "one"} and obs[0].session_id == "s1", "fields must round-trip"

    # Equal timestamps and out-of-order appends: the order is (ts, id), whatever the append order.
    tie = _tenant()
    base = now - 30
    late_old = Event(tenant_id=tie, kind="observation", actor="a", payload={"text": "oldest, appended last"},
                     id="evt_0", ts=base - 1)
    ties = [Event(tenant_id=tie, kind="observation", actor="a", payload={"text": n}, id=f"evt_{n}", ts=base)
            for n in ("c", "a", "b")]
    for e in (*ties, late_old):
        await log.append(e)
    ordered = [e.id for e in await log.read(tie)]
    assert ordered == ["evt_0", "evt_a", "evt_b", "evt_c"], f"read must order by (ts, id), got {ordered}"
    assert [e.id for e in await log.read(tie, limit=2)] == ["evt_0", "evt_a"], \
        "limit must keep the first events in (ts, id) order, not the first appended"
    assert [e.id for e in await log.read(tie, limit=2, newest=True)] == ["evt_b", "evt_c"]
    assert [e.id for e in await log.read(tie, since_ts=base - 1)] == ["evt_a", "evt_b", "evt_c"]

    assert await log.delete(other, [e1.id]) == 0, "tenant isolation violated on delete"
    assert await log.delete(t, [e1.id, "evt_missing"]) == 1, "delete must count only existing events"
    assert e1.id not in {e.id for e in await log.read(t)}


async def check_store_concurrency(store: MemoryStore, *, writers: int = 12, dimensions: int = 3) -> None:
    """MemoryStore atomicity contract.

    1. N concurrent write_versioned calls for one (tenant, scope, key) leave exactly one ACTIVE
       row, and every other version is SUPERSEDED (no lost or duplicated versions)
    2. writing identical content to an ACTIVE row is a no-op returning the existing row
    3. write_versioned(expect=PROPOSED) succeeds once; a second promotion raises Conflict
    4. concurrent update_many calls never lose an update
    """
    t = _tenant()

    def mem(content: str, status: MemoryStatus = MemoryStatus.ACTIVE) -> Memory:
        return _memory(t, "editor", content, status=status, dimensions=dimensions)

    results = await asyncio.gather(*(store.write_versioned(mem(f"editor v{i}")) for i in range(writers)))
    rows = await store.find(t, key="editor", limit=1000)
    active = [m for m in rows if m.status is MemoryStatus.ACTIVE]
    assert len(active) == 1, f"expected exactly one ACTIVE version, found {len(active)}"
    assert len(rows) == writers, f"expected {writers} stored versions, found {len(rows)}"
    assert sorted(m.version for m in rows) == list(range(1, writers + 1)), "versions must be 1..N without gaps"
    assert all(r.written is not None for r in results)

    (current,) = active
    again = await store.write_versioned(mem(current.content))
    assert again.written is None and again.duplicate is not None and again.duplicate.id == current.id, \
        "identical content must deduplicate to the ACTIVE row"

    proposal = mem("editor via review", MemoryStatus.PROPOSED)
    await store.write_versioned(proposal)
    promoted = proposal.evolve(status=MemoryStatus.ACTIVE)
    outcome = await store.write_versioned(promoted, expect=MemoryStatus.PROPOSED)
    assert outcome.written is not None and outcome.written.supersedes == current.id
    try:
        await store.write_versioned(promoted, expect=MemoryStatus.PROPOSED)
    except Conflict:
        pass
    else:
        raise AssertionError("promoting twice must raise Conflict")

    counter = _memory(t, "counter", "feedback target", dimensions=dimensions)
    await store.put(counter)

    def bump(m: Memory) -> Memory:
        n = int(m.metadata.get("n", 0)) + 1
        return m.evolve(metadata={**m.metadata, "n": n})

    await asyncio.gather(*(store.update_many(t, [counter.id], bump) for _ in range(writers)))
    (final,) = await store.get_many(t, [counter.id])
    assert final.metadata.get("n") == writers, f"lost updates: expected {writers}, got {final.metadata.get('n')}"
    assert await store.update_many(t, [counter.id], lambda m: None) == [], "fn returning None leaves the row"


async def check_directory(directory: Directory) -> None:
    """Directory contract: tenant/kind-partitioned JSON documents with atomic update."""
    t, other = _tenant(), _tenant()
    await directory.put(t, "team", "core", {"id": "core", "members": ["a@x.io"]})
    assert await directory.get(t, "team", "core") == {"id": "core", "members": ["a@x.io"]}
    assert await directory.get(other, "team", "core") is None, "tenant isolation violated"
    assert await directory.get(t, "agent", "core") is None, "kinds must be separate"

    def add(member: str):
        def fn(doc):
            doc = doc or {"id": "core", "members": []}
            return {**doc, "members": sorted({*doc["members"], member})}
        return fn

    await asyncio.gather(*(directory.update(t, "team", "core", add(f"u{i}@x.io")) for i in range(8)))
    members = (await directory.get(t, "team", "core"))["members"]
    assert len(members) == 9, f"concurrent updates lost members: {members}"
    await directory.put(t, "team", "alpha", {"id": "alpha"})
    assert [d["id"] for d in await directory.list(t, "team")] == ["alpha", "core"], "list is ordered by id"
    assert await directory.update(t, "team", "alpha", lambda doc: None) is None
    assert await directory.get(t, "team", "alpha") is None, "update returning None deletes"
    assert await directory.delete(t, "team", "core") is True and await directory.delete(t, "team", "core") is False
