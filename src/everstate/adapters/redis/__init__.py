"""Redis 8 / Memorystore adapters: store, vector index, cache, event stream, directory.

With `EVERSTATE_PROFILE=redis` Redis serves the whole system; with `gcp` it is the cache only.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Mapping, Sequence

from everstate.domain import Conflict, Event

from .client import Keys, shared_client, tenant_tag
from .index import RedisVectorIndex, build_index
from .store import RedisMemoryStore, WatchError, build_store

_TX_RETRIES = 50


class RedisCache:
    def __init__(self, client: Any, keys: Keys) -> None:
        self._r, self._k = client, keys

    async def get(self, key: str) -> bytes | None:
        return await self._r.get(self._k.cache(key))

    async def get_many(self, keys: Sequence[str]) -> list[bytes | None]:
        if not keys:
            return []
        # A pipeline of GETs rather than MGET: cache keys span hash slots in cluster mode.
        async with self._r.pipeline(transaction=False) as pipe:
            for k in keys:
                pipe.get(self._k.cache(k))
            return list(await pipe.execute())

    async def set(self, key: str, value: bytes, *, ttl_seconds: int | None = None) -> None:
        await self._r.set(self._k.cache(key), value, ex=ttl_seconds)

    async def delete(self, *keys: str) -> int:
        if not keys:
            return 0
        async with self._r.pipeline(transaction=False) as pipe:
            for k in keys:
                pipe.delete(self._k.cache(k))
            return sum(int(x) for x in await pipe.execute())

    async def incr(self, key: str) -> int:
        return int(await self._r.incr(self._k.cache(key)))

    async def health(self) -> Mapping[str, Any]:
        try:
            return {"ok": bool(await self._r.ping()), "backend": "redis"}
        except Exception as exc:  # pragma: no cover - network
            return {"ok": False, "backend": "redis", "error": str(exc)}


class RedisEventLog:
    """Redis Streams, one capped stream per tenant (XADD MAXLEN ~ N).

    Filters (kind, session, actor, expiry) are applied while scanning the tenant's stream, so
    reads cost O(events in the tenant's stream). That is fine for the `redis` profile's target
    size; the `gcp` profile's Spanner event log is indexed by actor and session.
    """

    _BATCH = 500
    _SKEW_MARGIN = 60.0   # seconds

    def __init__(self, client: Any, keys: Keys, maxlen: int) -> None:
        self._r, self._k, self._maxlen = client, keys, maxlen

    async def append(self, event: Event) -> None:
        await self._r.xadd(
            self._k.stream(event.tenant_id),
            {"e": json.dumps(event.to_dict(), separators=(",", ":"))},
            maxlen=self._maxlen,
            approximate=True,
        )

    async def _scan(self, tenant_id: str, start: str = "-"):  # noqa: ANN202 - async generator
        cursor = start
        while True:
            batch = await self._r.xrange(self._k.stream(tenant_id), min=cursor, max="+", count=self._BATCH)
            if not batch:
                return
            for stream_id, fields in batch:
                yield stream_id, Event.from_dict(json.loads(fields[b"e"]))
            last = batch[-1][0].decode()
            ms, _, seq = last.partition("-")
            cursor = f"{ms}-{int(seq) + 1}"
            if len(batch) < self._BATCH:
                return

    async def read(self, tenant_id: str, *, kinds: Sequence[str] | None = None, since_ts: float | None = None,
                   session_id: str | None = None, actor: str | None = None, limit: int = 1000,
                   newest: bool = False) -> list[Event]:
        # Stream ids are the Redis server's append times, not event timestamps: start the scan a
        # margin before since_ts (app/server clock skew), filter exactly, and keep scanning to the
        # end, because append order is not timestamp order and "oldest `limit`" must be exact.
        start = f"{max(0, int((since_ts - self._SKEW_MARGIN) * 1000))}" if since_ts else "-"
        kind_set = set(kinds) if kinds else None
        out: list[Event] = []
        async for _, ev in self._scan(tenant_id, start):
            if ((kind_set is None or ev.kind in kind_set) and (since_ts is None or ev.ts > since_ts)
                    and (session_id is None or ev.session_id == session_id)
                    and (actor is None or ev.actor == actor) and not ev.expired):
                out.append(ev)
        out.sort(key=lambda e: (e.ts, e.id))
        return out[-limit:] if newest else out[:limit]

    async def delete(self, tenant_id: str, ids: Sequence[str]) -> int:
        doomed = set(ids)
        if not doomed:
            return 0
        stream_ids = [sid async for sid, ev in self._scan(tenant_id) if ev.id in doomed]
        if not stream_ids:
            return 0
        return int(await self._r.xdel(self._k.stream(tenant_id), *stream_ids))

    async def health(self) -> Mapping[str, Any]:
        try:
            return {"ok": bool(await self._r.ping()), "backend": "redis"}
        except Exception as exc:  # pragma: no cover - network
            return {"ok": False, "backend": "redis", "error": str(exc)}


class RedisDirectory:
    """One HASH per (tenant, kind): field = document id, value = JSON."""

    def __init__(self, client: Any, keys: Keys) -> None:
        self._r, self._k = client, keys

    def _key(self, tenant_id: str, kind: str) -> str:
        return f"{self._k.p}:dir:{{{tenant_tag(tenant_id)}}}:{kind}"

    async def get(self, tenant_id: str, kind: str, ident: str) -> dict[str, Any] | None:
        raw = await self._r.hget(self._key(tenant_id, kind), ident)
        return json.loads(raw) if raw else None

    async def list(self, tenant_id: str, kind: str, *, limit: int = 1000) -> list[dict[str, Any]]:
        raw = await self._r.hgetall(self._key(tenant_id, kind))
        items = sorted(((k.decode() if isinstance(k, bytes) else k), v) for k, v in raw.items())
        return [json.loads(v) for _, v in items[:limit]]

    async def put(self, tenant_id: str, kind: str, ident: str, doc: Mapping[str, Any]) -> None:
        await self._r.hset(self._key(tenant_id, kind), ident, json.dumps(dict(doc), separators=(",", ":")))

    async def update(self, tenant_id: str, kind: str, ident: str,
                     fn: Callable[[dict[str, Any] | None], Mapping[str, Any] | None]) -> dict[str, Any] | None:
        key = self._key(tenant_id, kind)
        for _ in range(_TX_RETRIES):
            async with self._r.pipeline(transaction=True) as pipe:
                try:
                    await pipe.watch(key)
                    raw = await pipe.hget(key, ident)
                    new = fn(json.loads(raw) if raw else None)
                    pipe.multi()
                    if new is None:
                        pipe.hdel(key, ident)
                    else:
                        pipe.hset(key, ident, json.dumps(dict(new), separators=(",", ":")))
                    await pipe.execute()
                    return dict(new) if new is not None else None
                except WatchError:
                    continue
        raise Conflict(f"directory update of {kind}/{ident} kept losing races")

    async def delete(self, tenant_id: str, kind: str, ident: str) -> bool:
        return bool(await self._r.hdel(self._key(tenant_id, kind), ident))

    async def health(self) -> Mapping[str, Any]:
        try:
            return {"ok": bool(await self._r.ping()), "backend": "redis"}
        except Exception as exc:  # pragma: no cover - network
            return {"ok": False, "backend": "redis", "error": str(exc)}


def build_cache(settings: Any, ctx: Any) -> RedisCache:
    return RedisCache(shared_client(settings, ctx), Keys(settings.redis.key_prefix))


def build_events(settings: Any, ctx: Any) -> RedisEventLog:
    return RedisEventLog(shared_client(settings, ctx), Keys(settings.redis.key_prefix), settings.redis.stream_maxlen)


def build_directory(settings: Any, ctx: Any) -> RedisDirectory:
    return RedisDirectory(shared_client(settings, ctx), Keys(settings.redis.key_prefix))


__all__ = ["RedisCache", "RedisDirectory", "RedisEventLog", "RedisMemoryStore", "RedisVectorIndex",
           "build_cache", "build_directory", "build_events", "build_index", "build_store"]
