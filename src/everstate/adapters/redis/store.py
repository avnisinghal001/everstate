"""Redis as the memory system of record (the `redis` profile).

Layout per tenant (all keys share the `{tenant}` hash tag):
    es:m:{t}:<id>    HASH  doc=<json>, t, s, k, st, u   (+ vec when the Query Engine index is colocated)
    es:z:{t}         ZSET  id -> updated_at              (newest-first listing)
    es:k:{t}:<key>   SET   ids sharing a canonical key   (history / find by key)
    es:a:{t}:<s>:<key> SET ACTIVE ids for one (scope, key) (what versioned writes WATCH)
Session-scope memories get PEXPIREAT so working memory evaporates on its own.

Atomicity: write_versioned and update_many run through `optimistic()`: WATCH the active set
and the rows read, then MULTI/EXEC, retrying on WatchError. Every key of a tenant shares the
`{tenant}` hash tag, so the transaction is single-slot in cluster mode.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
from typing import Any, Awaitable, Callable, Mapping, Sequence, TypeVar

from everstate.domain import (
    Conflict, Memory, MemoryKind, MemoryStatus, Scope, VersionedWrite, plan_versioned_write,
)
from everstate.vectors import from_float32_bytes, to_float32_bytes

from .client import Keys, scope_tag, shared_client, tenant_tag

try:
    from redis.exceptions import WatchError
except ImportError:  # pragma: no cover - redis is a core dependency
    WatchError = Exception  # type: ignore[assignment,misc]

log = logging.getLogger("everstate.redis.store")
_SCAN_BATCH = 200
_SCAN_CAP = 5_000
TX_RETRIES = 50   # optimistic-transaction attempts before giving up with Conflict
T = TypeVar("T")


class RedisMemoryStore:
    def __init__(self, client: Any, keys: Keys) -> None:
        self._r = client
        self._k = keys

    def _fields(self, m: Memory) -> dict[str, Any]:
        fields = {
            "doc": json.dumps(m.to_dict(include_embedding=False), separators=(",", ":")),
            "t": tenant_tag(m.tenant_id),
            "s": scope_tag(m.scope.key),
            "k": m.kind.value,
            "st": m.status.value,
            "u": m.updated_at,
        }
        if m.embedding is not None:
            fields["emb"] = to_float32_bytes(m.embedding)   # store's copy; the index keeps its own
        return fields

    def _write(self, pipe: Any, m: Memory) -> None:
        key = self._k.memory(m.tenant_id, m.id)
        pipe.hset(key, mapping=self._fields(m))
        pipe.zadd(self._k.timeline(m.tenant_id), {m.id: m.updated_at})
        pipe.sadd(self._k.by_key(m.tenant_id, m.key), m.id)
        active = self._k.active(m.tenant_id, m.scope.key, m.key)
        if m.status is MemoryStatus.ACTIVE:
            pipe.sadd(active, m.id)
        else:
            pipe.srem(active, m.id)
        if m.expires_at is not None:
            pipe.pexpireat(key, int(m.expires_at * 1000))

    async def put(self, memory: Memory) -> None:
        await self.put_many([memory])

    async def put_many(self, memories: Sequence[Memory]) -> None:
        if not memories:
            return
        async with self._r.pipeline(transaction=False) as pipe:
            for m in memories:
                self._write(pipe, m)
            await pipe.execute()

    @staticmethod
    def _decode(doc: bytes | None, emb: bytes | None) -> Memory | None:
        if not doc:
            return None
        data = json.loads(doc)
        if emb:
            data["embedding"] = from_float32_bytes(emb)
        m = Memory.from_dict(data)
        return None if m.expired else m

    async def get_many(self, tenant_id: str, ids: Sequence[str]) -> list[Memory]:
        if not ids:
            return []
        async with self._r.pipeline(transaction=False) as pipe:
            for i in ids:
                pipe.hmget(self._k.memory(tenant_id, i), ["doc", "emb"])
            rows = await pipe.execute()
        return [m for doc, emb in rows if (m := self._decode(doc, emb)) is not None]

    async def _read_watched(self, pipe: Any, tenant_id: str, ids: Sequence[str]) -> dict[str, Memory]:
        """Read rows on a pipeline in immediate (WATCH) mode."""
        out: dict[str, Memory] = {}
        for i in ids:
            doc, emb = await pipe.hmget(self._k.memory(tenant_id, i), ["doc", "emb"])
            m = self._decode(doc, emb)
            if m is not None:
                out[i] = m
        return out

    async def write_versioned(self, memory: Memory, *, expect: MemoryStatus | None = None) -> VersionedWrite:
        t = memory.tenant_id
        active_key = self._k.active(t, memory.scope.key, memory.key)

        async def attempt(pipe: Any) -> VersionedWrite:
            await pipe.watch(active_key, self._k.memory(t, memory.id))
            ids = [i.decode() for i in await pipe.smembers(active_key)]
            if ids:
                await pipe.watch(*[self._k.memory(t, i) for i in ids])
            rows = await self._read_watched(pipe, t, list(dict.fromkeys([*ids, memory.id])))
            active = [m for i, m in rows.items() if i in ids
                      and m.scope == memory.scope and m.key == memory.key and m.status is MemoryStatus.ACTIVE]
            outcome, writes = plan_versioned_write(memory, active, rows.get(memory.id), expect)
            pipe.multi()
            for m in writes:
                self._write(pipe, m)
            await pipe.execute()
            return outcome

        return await optimistic(self._r, attempt, what=f"write_versioned for key {memory.key!r}")

    async def update_many(self, tenant_id: str, ids: Sequence[str],
                          fn: Callable[[Memory], Memory | None]) -> list[Memory]:
        ids = list(dict.fromkeys(ids))
        if not ids:
            return []

        async def attempt(pipe: Any) -> list[Memory]:
            await pipe.watch(*[self._k.memory(tenant_id, i) for i in ids])
            rows = await self._read_watched(pipe, tenant_id, ids)
            changed = []
            for i in ids:
                if i in rows and (new := fn(rows[i])) is not None:
                    if new.id != i or new.tenant_id != tenant_id:
                        raise ValueError("update_many must not change id or tenant")
                    changed.append(new)
            pipe.multi()
            for m in changed:
                self._write(pipe, m)
            await pipe.execute()
            return changed

        return await optimistic(self._r, attempt, what="update_many")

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

        def keep(m: Memory) -> bool:
            return (
                (scope_keys is None or m.scope.key in scope_keys)
                and (statuses is None or m.status in statuses)
                and (kinds is None or m.kind in kinds)
                and (key is None or m.key == key)
            )

        if key is not None:
            ids = [i.decode() for i in await self._r.smembers(self._k.by_key(tenant_id, key))]
            found = [m for m in await self.get_many(tenant_id, ids) if keep(m)]
            found.sort(key=lambda m: m.updated_at, reverse=True)
            return found[:limit]

        out: list[Memory] = []
        timeline = self._k.timeline(tenant_id)
        stale: list[str] = []
        for start in range(0, _SCAN_CAP, _SCAN_BATCH):
            ids = [i.decode() for i in await self._r.zrevrange(timeline, start, start + _SCAN_BATCH - 1)]
            if not ids:
                break
            batch = {m.id: m for m in await self.get_many(tenant_id, ids)}
            stale += [i for i in ids if i not in batch]
            out += [m for i in ids if (m := batch.get(i)) is not None and keep(m)]
            if len(out) >= limit:
                break
        if stale:  # expired session memories: lazily trim the timeline
            await self._r.zrem(timeline, *stale)
        return out[:limit]

    async def delete(self, tenant_id: str, ids: Sequence[str]) -> int:
        if not ids:
            return 0
        docs = await self.get_many(tenant_id, ids)
        async with self._r.pipeline(transaction=False) as pipe:
            for i in ids:
                pipe.delete(self._k.memory(tenant_id, i))
            pipe.zrem(self._k.timeline(tenant_id), *ids)
            for m in docs:
                pipe.srem(self._k.by_key(tenant_id, m.key), m.id)
                pipe.srem(self._k.active(tenant_id, m.scope.key, m.key), m.id)
            results = await pipe.execute()
        return sum(int(r) for r in results[: len(ids)])

    async def health(self) -> Mapping[str, Any]:
        return {**await ping(self._r), "atomic": "watch/multi", "persistence": await persistence(self._r)}


async def optimistic(client: Any, attempt: Callable[[Any], Awaitable[T]], *, what: str) -> T:
    """Run `attempt(pipe)` as a Redis optimistic transaction and retry it when a watched key changes.

    `attempt` WATCHes keys and reads them in immediate mode, then calls `pipe.multi()`, queues its
    writes and executes. EXEC fails with WatchError if anything watched changed meanwhile; the
    attempt is then rerun after a short jittered pause (to de-synchronise competing writers).
    """
    for n in range(TX_RETRIES):
        async with client.pipeline(transaction=True) as pipe:
            try:
                return await attempt(pipe)
            except WatchError:
                await asyncio.sleep(random.uniform(0, 0.002 * (n + 1)))
    raise Conflict(f"{what} kept losing races; retry later")


async def ping(client: Any) -> dict[str, Any]:
    """Health probe shared by every Redis adapter."""
    try:
        return {"ok": bool(await client.ping()), "backend": "redis"}
    except Exception as exc:  # pragma: no cover - network
        return {"ok": False, "backend": "redis", "error": str(exc)}


async def persistence(client: Any) -> dict[str, Any]:
    """Whether this Redis keeps data across a restart: AOF on, or RDB snapshots scheduled.
    `durable` is None when it cannot be determined (managed services often block CONFIG)."""
    out: dict[str, Any] = {"aof": None, "rdb_save": None, "durable": None}
    try:
        info = await client.info("persistence")
        out["aof"] = bool(int(info.get("aof_enabled", 0)))
    except Exception:  # noqa: BLE001 - diagnostics only
        return out
    try:
        save = (await client.config_get("save")).get("save", "")
        out["rdb_save"] = save or ""
        out["durable"] = out["aof"] or bool(save.strip())
    except Exception:  # noqa: BLE001 - CONFIG is disabled on Memorystore and some hosts
        out["durable"] = True if out["aof"] else None
    return out


def build_store(settings: Any, ctx: Any) -> RedisMemoryStore:
    return RedisMemoryStore(shared_client(settings, ctx), Keys(settings.redis.key_prefix))
