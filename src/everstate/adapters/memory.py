"""In-process adapters: zero dependencies, deterministic, used by tests and the local profile.

Not durable and not shared across processes (the service refuses to run them on Cloud Run
unless explicitly allowed). Everything is tenant-partitioned exactly like the production
adapters, and every adapter passes the same contract kit, so behaviour carries over.

Atomicity: one asyncio.Lock per store serialises write_versioned / update_many. Reads never
await while iterating, so they always see a consistent snapshot of the dicts.
"""

from __future__ import annotations

import asyncio
import copy
import heapq
import time
from collections import OrderedDict, defaultdict
from typing import Any, Callable, Mapping, Sequence

from everstate.domain import (
    Event, Hit, Memory, MemoryKind, MemoryStatus, Scope, VersionedWrite, plan_versioned_write,
)
from everstate.ports import IndexEntry
from everstate.vectors import check_dimensions, cosine


class InMemoryStore:
    def __init__(self) -> None:
        self._rows: dict[str, dict[str, Memory]] = defaultdict(dict)
        self._active: dict[tuple[str, str, str], set[str]] = defaultdict(set)   # (tenant, scope, key) -> ids
        self._lock = asyncio.Lock()

    def _store(self, m: Memory) -> None:
        old = self._rows[m.tenant_id].get(m.id)
        if old is not None:
            self._active[(old.tenant_id, old.scope.key, old.key)].discard(old.id)
        self._rows[m.tenant_id][m.id] = m
        if m.status is MemoryStatus.ACTIVE:
            self._active[(m.tenant_id, m.scope.key, m.key)].add(m.id)

    async def put(self, memory: Memory) -> None:
        await self.put_many([memory])

    async def put_many(self, memories: Sequence[Memory]) -> None:
        async with self._lock:
            for m in memories:
                self._store(m)

    async def write_versioned(self, memory: Memory, *, expect: MemoryStatus | None = None) -> VersionedWrite:
        async with self._lock:
            rows = self._rows[memory.tenant_id]
            current = rows.get(memory.id)
            ids = self._active.get((memory.tenant_id, memory.scope.key, memory.key), set())
            active = [m for i in ids if (m := rows.get(i)) is not None and not m.expired]
            outcome, writes = plan_versioned_write(memory, active, current, expect)
            for m in writes:
                self._store(m)
            return outcome

    async def update_many(self, tenant_id: str, ids: Sequence[str],
                          fn: Callable[[Memory], Memory | None]) -> list[Memory]:
        async with self._lock:
            rows = self._rows.get(tenant_id, {})
            out = []
            for i in dict.fromkeys(ids):
                m = rows.get(i)
                if m is None or m.expired:
                    continue
                new = fn(m)
                if new is not None:
                    if new.id != m.id or new.tenant_id != m.tenant_id:
                        raise ValueError("update_many must not change id or tenant")
                    self._store(new)
                    out.append(new)
            return out

    async def get_many(self, tenant_id: str, ids: Sequence[str]) -> list[Memory]:
        rows = self._rows.get(tenant_id, {})
        return [m for i in ids if (m := rows.get(i)) is not None and not m.expired]

    async def find(
        self,
        tenant_id: str,
        *,
        scopes: Sequence[Scope] | None = None,
        statuses: Sequence[MemoryStatus] | None = None,
        kinds: Sequence[MemoryKind] | None = None,
        key: str | None = None,
        limit: int = 100,
    ) -> list[Memory]:
        scope_keys = {s.key for s in scopes} if scopes else None
        out = [
            m
            for m in self._rows.get(tenant_id, {}).values()
            if not m.expired
            and (scope_keys is None or m.scope.key in scope_keys)
            and (statuses is None or m.status in statuses)
            and (kinds is None or m.kind in kinds)
            and (key is None or m.key == key)
        ]
        out.sort(key=lambda m: m.updated_at, reverse=True)
        return out[:limit]

    async def delete(self, tenant_id: str, ids: Sequence[str]) -> int:
        async with self._lock:
            rows = self._rows.get(tenant_id, {})
            removed = 0
            for i in dict.fromkeys(ids):
                m = rows.pop(i, None)
                if m is not None:
                    self._active[(m.tenant_id, m.scope.key, m.key)].discard(m.id)
                    removed += 1
            return removed

    async def health(self) -> Mapping[str, Any]:
        return {"ok": True, "backend": "memory", "durable": False, "tenants": len(self._rows)}


class InMemoryVectorIndex:
    """Exact (brute-force) cosine search. O(n) per query; fine up to ~10^5 vectors."""

    colocated = False

    def __init__(self, dimensions: int) -> None:
        self.dimensions = dimensions
        self._vectors: dict[str, dict[str, IndexEntry]] = defaultdict(dict)

    async def ensure(self) -> None:
        return None

    async def upsert(self, tenant_id: str, entries: Sequence[IndexEntry]) -> None:
        for e in entries:
            check_dimensions(e.vector, self.dimensions)
            self._vectors[tenant_id][e.memory_id] = e

    async def delete(self, tenant_id: str, ids: Sequence[str]) -> int:
        bucket = self._vectors.get(tenant_id, {})
        return sum(1 for i in dict.fromkeys(ids) if bucket.pop(i, None) is not None)

    async def search(
        self,
        tenant_id: str,
        vector: Sequence[float],
        *,
        k: int,
        scope_keys: Sequence[str] | None = None,
        kinds: Sequence[str] | None = None,
    ) -> list[Hit]:
        check_dimensions(vector, self.dimensions)
        scope_set = set(scope_keys) if scope_keys else None
        kind_set = set(kinds) if kinds else None
        now = time.time()
        scored = (
            (cosine(vector, e.vector), e.memory_id)
            for e in list(self._vectors.get(tenant_id, {}).values())
            if (scope_set is None or e.scope_key in scope_set) and (kind_set is None or e.kind in kind_set)
            and (e.expires_at is None or e.expires_at > now)
        )
        return [Hit(mid, sim) for sim, mid in heapq.nlargest(k, scored)]

    async def health(self) -> Mapping[str, Any]:
        return {"ok": True, "backend": "memory", "durable": False,
                "vectors": sum(len(v) for v in self._vectors.values())}


class InMemoryCache:
    """LRU + TTL cache."""

    def __init__(self, max_items: int = 50_000) -> None:
        self._data: OrderedDict[str, tuple[bytes, float | None]] = OrderedDict()
        self._max = max_items

    async def get(self, key: str) -> bytes | None:
        item = self._data.get(key)
        if item is None:
            return None
        value, expires = item
        if expires is not None and expires <= time.monotonic():
            self._data.pop(key, None)
            return None
        self._data.move_to_end(key)
        return value

    async def get_many(self, keys: Sequence[str]) -> list[bytes | None]:
        return [await self.get(k) for k in keys]

    async def set(self, key: str, value: bytes, *, ttl_seconds: int | None = None) -> None:
        self._data[key] = (value, time.monotonic() + ttl_seconds if ttl_seconds else None)
        self._data.move_to_end(key)
        while len(self._data) > self._max:
            self._data.popitem(last=False)

    async def delete(self, *keys: str) -> int:
        return sum(1 for k in keys if self._data.pop(k, None) is not None)

    async def incr(self, key: str) -> int:
        raw = await self.get(key)
        value = int(raw or b"0") + 1
        await self.set(key, str(value).encode())
        return value

    async def health(self) -> Mapping[str, Any]:
        return {"ok": True, "backend": "memory", "items": len(self._data)}


class NullCache:
    """Disables caching while keeping the Cache contract."""

    async def get(self, key: str) -> bytes | None:
        return None

    async def get_many(self, keys: Sequence[str]) -> list[bytes | None]:
        return [None] * len(keys)

    async def set(self, key: str, value: bytes, *, ttl_seconds: int | None = None) -> None:
        return None

    async def delete(self, *keys: str) -> int:
        return 0

    async def incr(self, key: str) -> int:
        return 0


class InMemoryEventLog:
    def __init__(self, max_events: int = 100_000) -> None:
        self._events: dict[str, list[Event]] = defaultdict(list)
        self._max = max_events

    async def append(self, event: Event) -> None:
        bucket = self._events[event.tenant_id]
        bucket.append(event)
        if len(bucket) > self._max:
            del bucket[: len(bucket) - self._max]

    async def read(
        self,
        tenant_id: str,
        *,
        kinds: Sequence[str] | None = None,
        since_ts: float | None = None,
        session_id: str | None = None,
        actor: str | None = None,
        limit: int = 1000,
        newest: bool = False,
    ) -> list[Event]:
        kind_set = set(kinds) if kinds else None
        out = sorted(
            (e for e in self._events.get(tenant_id, [])
             if not e.expired
             and (kind_set is None or e.kind in kind_set)
             and (since_ts is None or e.ts > since_ts)
             and (session_id is None or e.session_id == session_id)
             and (actor is None or e.actor == actor)),
            key=lambda e: (e.ts, e.id),
        )
        return out[-limit:] if newest else out[:limit]

    async def delete(self, tenant_id: str, ids: Sequence[str]) -> int:
        doomed = set(ids)
        bucket = self._events.get(tenant_id, [])
        kept = [e for e in bucket if e.id not in doomed]
        removed = len(bucket) - len(kept)
        if removed:
            self._events[tenant_id] = kept
        return removed

    async def health(self) -> Mapping[str, Any]:
        return {"ok": True, "backend": "memory", "durable": False}


class InMemoryDirectory:
    def __init__(self) -> None:
        self._docs: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
        self._lock = asyncio.Lock()

    async def get(self, tenant_id: str, kind: str, ident: str) -> dict[str, Any] | None:
        doc = self._docs.get((tenant_id, kind), {}).get(ident)
        return copy.deepcopy(doc) if doc is not None else None

    async def list(self, tenant_id: str, kind: str, *, limit: int = 1000) -> list[dict[str, Any]]:
        bucket = self._docs.get((tenant_id, kind), {})
        return [copy.deepcopy(bucket[i]) for i in sorted(bucket)[:limit]]

    async def put(self, tenant_id: str, kind: str, ident: str, doc: Mapping[str, Any]) -> None:
        async with self._lock:
            self._docs[(tenant_id, kind)][ident] = copy.deepcopy(dict(doc))

    async def update(self, tenant_id: str, kind: str, ident: str,
                     fn: Callable[[dict[str, Any] | None], Mapping[str, Any] | None]) -> dict[str, Any] | None:
        async with self._lock:
            bucket = self._docs[(tenant_id, kind)]
            current = copy.deepcopy(bucket.get(ident))
            new = fn(current)
            if new is None:
                bucket.pop(ident, None)
                return None
            bucket[ident] = copy.deepcopy(dict(new))
            return copy.deepcopy(bucket[ident])

    async def delete(self, tenant_id: str, kind: str, ident: str) -> bool:
        async with self._lock:
            return self._docs.get((tenant_id, kind), {}).pop(ident, None) is not None

    async def health(self) -> Mapping[str, Any]:
        return {"ok": True, "backend": "memory", "durable": False}


# --------------------------------------------------------------------------- factories
def build_store(settings: Any, ctx: Any) -> InMemoryStore:
    return InMemoryStore()


def build_index(settings: Any, ctx: Any) -> InMemoryVectorIndex:
    return InMemoryVectorIndex(settings.embedding.dimensions)


def build_cache(settings: Any, ctx: Any) -> InMemoryCache:
    return InMemoryCache()


def build_null_cache(settings: Any, ctx: Any) -> NullCache:
    return NullCache()


def build_events(settings: Any, ctx: Any) -> InMemoryEventLog:
    return InMemoryEventLog()


def build_directory(settings: Any, ctx: Any) -> InMemoryDirectory:
    return InMemoryDirectory()
