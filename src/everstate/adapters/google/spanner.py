"""Cloud Spanner: the single system of record for the `gcp` profile.

Tables (see `ddl()`; also sql/everstate_spanner.sql and terraform/spanner.tf)
  EverstateMemories   one row per memory version, PRIMARY KEY (TenantId, MemoryId);
                      tenant-first keys keep a tenant's rows contiguous and every query tenant-bound.
                      Embedding ARRAY<FLOAT32>(vector_length=>N) lives in the row (colocated index).
                      ROW DELETION POLICY on ExpiresAt garbage-collects session working memory.
  EverstateEvents     the activity / audit log (observations expire via ExpiresAt).
  EverstateDirectory  teams, agents and API keys (authorization facts).

Vector search
  exact (default)  COSINE_DISTANCE over the caller's scopes through the covering ByScope index.
                   Any edition, strongly consistent: a memory is searchable when its commit returns.
                   Cost grows with rows per scope set (see docs/ARCHITECTURE.md for the limits).
  ann              APPROX_COSINE_DISTANCE through a vector index (Enterprise edition, `ddl(ann=True)`).

Atomicity: write_versioned / update_many / directory updates run inside read-write
transactions (`Database.run_in_transaction`, retried by the client on ABORTED). Reads in a
read-write transaction lock the scanned key ranges, so two concurrent writers of the same
(tenant, scope, key) serialize and exactly one version stays ACTIVE.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any, Callable, Mapping, Sequence

from everstate.domain import (
    AdapterUnavailable, ConfigurationError, Event, Hit, Memory, MemoryKind, MemoryStatus, Scope, VersionedWrite,
    plan_versioned_write,
)
from everstate.ports import IndexEntry

from ._sync import require_project, run_sync

try:
    from google.cloud import spanner
    from google.cloud.spanner_v1 import JsonObject, KeySet, param_types
except ImportError as exc:  # pragma: no cover
    raise AdapterUnavailable("Spanner adapters need `pip install everstate[gcp]` (google-cloud-spanner)") from exc

COLUMNS = (
    "TenantId", "MemoryId", "ScopeKey", "ScopeLevel", "Kind", "MemKey", "Content", "Confidence",
    "Status", "Embedding", "EmbeddingModel", "Doc", "CreatedAt", "UpdatedAt", "ExpiresAt",
    "Supersedes", "Version",
)
EVENT_COLUMNS = ("TenantId", "EventId", "Ts", "Kind", "Actor", "SessionId", "ScopeKey", "Payload", "ExpiresAt")
DIRECTORY_COLUMNS = ("TenantId", "Kind", "Id", "Doc", "UpdatedAt")


def ddl(table: str = "EverstateMemories", vector_index: str = "EverstateMemoriesByEmbedding", dimensions: int = 768,
        *, events_table: str = "EverstateEvents", directory_table: str = "EverstateDirectory",
        ann: bool = False) -> list[str]:
    stmts = [
        f"""CREATE TABLE {table} (
  TenantId STRING(320) NOT NULL,
  MemoryId STRING(64) NOT NULL,
  ScopeKey STRING(640) NOT NULL,
  ScopeLevel STRING(16) NOT NULL,
  Kind STRING(16) NOT NULL,
  MemKey STRING(256) NOT NULL,
  Content STRING(MAX) NOT NULL,
  Confidence FLOAT64 NOT NULL,
  Status STRING(16) NOT NULL,
  Embedding ARRAY<FLOAT32>(vector_length=>{dimensions}),
  EmbeddingModel STRING(128),
  Doc JSON NOT NULL,
  CreatedAt TIMESTAMP NOT NULL,
  UpdatedAt TIMESTAMP NOT NULL,
  ExpiresAt TIMESTAMP,
  Supersedes STRING(64),
  Version INT64 NOT NULL,
) PRIMARY KEY (TenantId, MemoryId),
  ROW DELETION POLICY (OLDER_THAN(ExpiresAt, INTERVAL 0 DAY))""",
        f"CREATE INDEX {table}ByKey ON {table}(TenantId, ScopeKey, MemKey, Status)",
        f"CREATE INDEX {table}ByUpdated ON {table}(TenantId, UpdatedAt DESC)",
        f"""CREATE INDEX {table}ByScope ON {table}(TenantId, ScopeKey, Status)
  STORING (Kind, Embedding, EmbeddingModel, ExpiresAt)""",
        f"""CREATE TABLE {events_table} (
  TenantId STRING(320) NOT NULL,
  EventId STRING(64) NOT NULL,
  Ts TIMESTAMP NOT NULL,
  Kind STRING(64) NOT NULL,
  Actor STRING(320) NOT NULL,
  SessionId STRING(640),
  ScopeKey STRING(640),
  Payload JSON NOT NULL,
  ExpiresAt TIMESTAMP,
) PRIMARY KEY (TenantId, EventId),
  ROW DELETION POLICY (OLDER_THAN(ExpiresAt, INTERVAL 0 DAY))""",
        f"CREATE INDEX {events_table}ByActorSession ON {events_table}(TenantId, Actor, SessionId, Ts)",
        f"CREATE INDEX {events_table}ByTs ON {events_table}(TenantId, Ts DESC)",
        f"""CREATE TABLE {directory_table} (
  TenantId STRING(320) NOT NULL,
  Kind STRING(32) NOT NULL,
  Id STRING(128) NOT NULL,
  Doc JSON NOT NULL,
  UpdatedAt TIMESTAMP NOT NULL OPTIONS (allow_commit_timestamp = true),
) PRIMARY KEY (TenantId, Kind, Id)""",
    ]
    if ann:
        stmts.append(f"""CREATE VECTOR INDEX {vector_index} ON {table}(Embedding)
  STORING (ScopeKey, Kind, Status, ExpiresAt)
  WHERE Embedding IS NOT NULL
  OPTIONS (distance_type = 'COSINE')""")
    return stmts


def _ts(value: float | None) -> dt.datetime | None:
    return None if value is None else dt.datetime.fromtimestamp(value, tz=dt.timezone.utc)


def _epoch(value: Any) -> float | None:
    return None if value is None else value.timestamp()


def _json(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    return json.loads(raw) if isinstance(raw, str) else dict(raw)


def _database(settings: Any, ctx: Any) -> Any:
    g = settings.google

    def build() -> Any:
        client = spanner.Client(project=require_project(settings))
        return client.instance(g.spanner_instance).database(g.spanner_database)

    return ctx.resource("spanner", build)


_STR = param_types.STRING
_STR_ARRAY = param_types.Array(param_types.STRING)


class SpannerMemoryStore:
    def __init__(self, database: Any, table: str) -> None:
        self._db = database
        self._table = table

    def _row(self, m: Memory) -> list[Any]:
        return [
            m.tenant_id, m.id, m.scope.key, m.scope.level.value, m.kind.value, m.key, m.content,
            float(m.confidence), m.status.value, list(m.embedding) if m.embedding is not None else None,
            m.embedding_model, JsonObject(m.to_dict(include_embedding=False)), _ts(m.created_at),
            _ts(m.updated_at), _ts(m.expires_at), m.supersedes, m.version,
        ]

    @staticmethod
    def _decode(rows: Any) -> list[Memory]:
        out = []
        for doc, emb in rows:
            data = _json(doc)
            data["embedding"] = list(emb) if emb is not None else None
            m = Memory.from_dict(data)
            if not m.expired:
                out.append(m)
        return out

    async def put(self, memory: Memory) -> None:
        await self.put_many([memory])

    async def put_many(self, memories: Sequence[Memory]) -> None:
        if not memories:
            return

        def write() -> None:
            with self._db.batch() as batch:
                batch.insert_or_update(self._table, columns=COLUMNS, values=[self._row(m) for m in memories])

        await run_sync(write)

    def _by_ids_sql(self) -> str:
        return f"SELECT Doc, Embedding FROM {self._table} WHERE TenantId = @tenant AND MemoryId IN UNNEST(@ids)"

    async def write_versioned(self, memory: Memory, *, expect: MemoryStatus | None = None) -> VersionedWrite:
        active_sql = (f"SELECT Doc, Embedding FROM {self._table}@{{FORCE_INDEX={self._table}ByKey}} "
                      "WHERE TenantId = @tenant AND ScopeKey = @scope AND MemKey = @key AND Status = 'active'")

        def tx(transaction: Any) -> VersionedWrite:
            found = self._decode(transaction.execute_sql(
                self._by_ids_sql(), params={"tenant": memory.tenant_id, "ids": [memory.id]},
                param_types={"tenant": _STR, "ids": _STR_ARRAY}))
            active = self._decode(transaction.execute_sql(
                active_sql, params={"tenant": memory.tenant_id, "scope": memory.scope.key, "key": memory.key},
                param_types={"tenant": _STR, "scope": _STR, "key": _STR}))
            outcome, writes = plan_versioned_write(memory, active, found[0] if found else None, expect)
            if writes:
                transaction.insert_or_update(self._table, columns=COLUMNS, values=[self._row(m) for m in writes])
            return outcome

        return await run_sync(self._db.run_in_transaction, tx)

    async def update_many(self, tenant_id: str, ids: Sequence[str],
                          fn: Callable[[Memory], Memory | None]) -> list[Memory]:
        ids = list(dict.fromkeys(ids))
        if not ids:
            return []

        def tx(transaction: Any) -> list[Memory]:
            rows = {m.id: m for m in self._decode(transaction.execute_sql(
                self._by_ids_sql(), params={"tenant": tenant_id, "ids": ids},
                param_types={"tenant": _STR, "ids": _STR_ARRAY}))}
            changed = []
            for i in ids:
                if i in rows and (new := fn(rows[i])) is not None:
                    if new.id != i or new.tenant_id != tenant_id:
                        raise ValueError("update_many must not change id or tenant")
                    changed.append(new)
            if changed:
                transaction.insert_or_update(self._table, columns=COLUMNS, values=[self._row(m) for m in changed])
            return changed

        return await run_sync(self._db.run_in_transaction, tx)

    async def _query(self, sql: str, params: Mapping[str, Any], types: Mapping[str, Any]) -> list[Memory]:
        def read() -> list[Memory]:
            with self._db.snapshot() as snap:
                return self._decode(snap.execute_sql(sql, params=dict(params), param_types=dict(types)))

        return await run_sync(read)

    async def get_many(self, tenant_id: str, ids: Sequence[str]) -> list[Memory]:
        if not ids:
            return []
        rows = await self._query(self._by_ids_sql(), {"tenant": tenant_id, "ids": list(ids)},
                                 {"tenant": _STR, "ids": _STR_ARRAY})
        by_id = {m.id: m for m in rows}
        return [by_id[i] for i in dict.fromkeys(ids) if i in by_id]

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
        where = ["TenantId = @tenant", "(ExpiresAt IS NULL OR ExpiresAt > CURRENT_TIMESTAMP())"]
        params: dict[str, Any] = {"tenant": tenant_id, "limit": limit}
        types: dict[str, Any] = {"tenant": _STR, "limit": param_types.INT64}
        for name, values, col in (("scopes", [s.key for s in scopes or []], "ScopeKey"),
                                  ("statuses", [s.value for s in statuses or []], "Status"),
                                  ("kinds", [k.value for k in kinds or []], "Kind")):
            if values:
                where.append(f"{col} IN UNNEST(@{name})")
                params[name] = values
                types[name] = _STR_ARRAY
        if key is not None:
            where.append("MemKey = @key")
            params["key"], types["key"] = key, _STR
        sql = f"SELECT Doc, Embedding FROM {self._table} WHERE {' AND '.join(where)} ORDER BY UpdatedAt DESC LIMIT @limit"
        return await self._query(sql, params, types)

    async def delete(self, tenant_id: str, ids: Sequence[str]) -> int:
        ids = list(dict.fromkeys(ids))
        if not ids:
            return 0
        sql = f"SELECT MemoryId FROM {self._table} WHERE TenantId = @tenant AND MemoryId IN UNNEST(@ids)"

        def tx(transaction: Any) -> int:
            existing = [r[0] for r in transaction.execute_sql(sql, params={"tenant": tenant_id, "ids": ids},
                                                              param_types={"tenant": _STR, "ids": _STR_ARRAY})]
            if existing:
                transaction.delete(self._table, KeySet(keys=[[tenant_id, i] for i in existing]))
            return len(existing)

        return await run_sync(self._db.run_in_transaction, tx)

    async def health(self) -> Mapping[str, Any]:
        def ping() -> bool:
            with self._db.snapshot() as snap:
                return list(snap.execute_sql("SELECT 1"))[0][0] == 1

        try:
            return {"ok": await run_sync(ping), "backend": "spanner", "atomic": "read-write transactions"}
        except Exception as exc:  # pragma: no cover - network
            return {"ok": False, "backend": "spanner", "error": str(exc)}


class SpannerVectorIndex:
    """Vectors live in the memory rows (colocated): upsert/delete are no-ops."""

    colocated = True

    def __init__(self, database: Any, table: str, vector_index: str, dimensions: int, mode: str, leaves: int) -> None:
        if mode not in ("ann", "exact"):
            raise ConfigurationError(f"spanner_search must be 'ann' or 'exact', got {mode!r}")
        self.dimensions = dimensions
        self._db, self._table, self._vix = database, table, vector_index
        self._mode, self._leaves = mode, leaves

    async def ensure(self) -> None:
        return None   # schema is applied with `python -m everstate ddl` / Terraform

    async def upsert(self, tenant_id: str, entries: Sequence[IndexEntry]) -> None:
        return None

    async def delete(self, tenant_id: str, ids: Sequence[str]) -> int:
        return 0

    def _sql(self, scoped: bool, kinds: bool) -> str:
        if self._mode == "ann":
            dist = f"""APPROX_COSINE_DISTANCE(Embedding, @q, options => JSON '{{"num_leaves_to_search": {self._leaves}}}')"""
            source = f"{self._table}@{{FORCE_INDEX={self._vix}}}"
        else:
            dist = "COSINE_DISTANCE(Embedding, @q)"
            # The covering ByScope index turns an exact scan into a scan of the caller's scopes only.
            source = f"{self._table}@{{FORCE_INDEX={self._table}ByScope}}" if scoped else self._table
        where = ["Embedding IS NOT NULL", "TenantId = @tenant", "Status = 'active'",
                 "(ExpiresAt IS NULL OR ExpiresAt > CURRENT_TIMESTAMP())"]
        if scoped:
            where.append("ScopeKey IN UNNEST(@scopes)")
        if kinds:
            where.append("Kind IN UNNEST(@kinds)")
        return f"SELECT MemoryId, {dist} AS Dist FROM {source} WHERE {' AND '.join(where)} ORDER BY Dist LIMIT @k"

    async def search(self, tenant_id: str, vector: Sequence[float], *, k: int,
                     scope_keys: Sequence[str] | None = None, kinds: Sequence[str] | None = None) -> list[Hit]:
        params: dict[str, Any] = {"q": list(vector), "tenant": tenant_id, "k": k}
        types: dict[str, Any] = {"q": param_types.Array(param_types.FLOAT32), "tenant": _STR, "k": param_types.INT64}
        if scope_keys:
            params["scopes"], types["scopes"] = list(scope_keys), _STR_ARRAY
        if kinds:
            params["kinds"], types["kinds"] = list(kinds), _STR_ARRAY
        sql = self._sql(bool(scope_keys), bool(kinds))

        def read() -> list[Hit]:
            with self._db.snapshot() as snap:
                return [Hit(mid, 1.0 - float(dist)) for mid, dist in snap.execute_sql(sql, params=params, param_types=types)]

        return await run_sync(read)


class SpannerEventLog:
    def __init__(self, database: Any, table: str) -> None:
        self._db, self._table = database, table

    async def append(self, event: Event) -> None:
        row = [event.tenant_id, event.id, _ts(event.ts), event.kind, event.actor, event.session_id,
               event.scope.key if event.scope else None, JsonObject(dict(event.payload)), _ts(event.expires_at)]

        def write() -> None:
            with self._db.batch() as batch:
                batch.insert_or_update(self._table, columns=EVENT_COLUMNS, values=[row])

        await run_sync(write)

    async def read(self, tenant_id: str, *, kinds: Sequence[str] | None = None, since_ts: float | None = None,
                   session_id: str | None = None, actor: str | None = None, limit: int = 1000,
                   newest: bool = False) -> list[Event]:
        where = ["TenantId = @tenant", "(ExpiresAt IS NULL OR ExpiresAt > CURRENT_TIMESTAMP())"]
        params: dict[str, Any] = {"tenant": tenant_id, "limit": limit}
        types: dict[str, Any] = {"tenant": _STR, "limit": param_types.INT64}
        if kinds:
            where.append("Kind IN UNNEST(@kinds)")
            params["kinds"], types["kinds"] = list(kinds), _STR_ARRAY
        if since_ts is not None:
            where.append("Ts > @since")
            params["since"], types["since"] = _ts(since_ts), param_types.TIMESTAMP
        if session_id is not None:
            where.append("SessionId = @session")
            params["session"], types["session"] = session_id, _STR
        if actor is not None:
            where.append("Actor = @actor")
            params["actor"], types["actor"] = actor, _STR
        order = "DESC" if newest else "ASC"
        sql = (f"SELECT EventId, Ts, Kind, Actor, SessionId, ScopeKey, Payload, ExpiresAt FROM {self._table} "
               f"WHERE {' AND '.join(where)} ORDER BY Ts {order} LIMIT @limit")

        def run() -> list[Event]:
            with self._db.snapshot() as snap:
                out = [Event(tenant_id=tenant_id, id=eid, ts=_epoch(ts) or 0.0, kind=kind, actor=act,
                             session_id=sid, scope=Scope.parse(scope) if scope else None, payload=_json(payload),
                             expires_at=_epoch(exp))
                       for eid, ts, kind, act, sid, scope, payload, exp in snap.execute_sql(
                           sql, params=params, param_types=types)]
            return list(reversed(out)) if newest else out

        return await run_sync(run)

    async def delete(self, tenant_id: str, ids: Sequence[str]) -> int:
        ids = list(dict.fromkeys(ids))
        if not ids:
            return 0
        sql = f"SELECT EventId FROM {self._table} WHERE TenantId = @tenant AND EventId IN UNNEST(@ids)"

        def tx(transaction: Any) -> int:
            existing = [r[0] for r in transaction.execute_sql(sql, params={"tenant": tenant_id, "ids": ids},
                                                              param_types={"tenant": _STR, "ids": _STR_ARRAY})]
            if existing:
                transaction.delete(self._table, KeySet(keys=[[tenant_id, i] for i in existing]))
            return len(existing)

        return await run_sync(self._db.run_in_transaction, tx)


class SpannerDirectory:
    def __init__(self, database: Any, table: str) -> None:
        self._db, self._table = database, table

    def _key_sql(self) -> str:
        return f"SELECT Doc FROM {self._table} WHERE TenantId = @tenant AND Kind = @kind AND Id = @id"

    @staticmethod
    def _params(tenant_id: str, kind: str, ident: str) -> tuple[dict[str, Any], dict[str, Any]]:
        return {"tenant": tenant_id, "kind": kind, "id": ident}, {"tenant": _STR, "kind": _STR, "id": _STR}

    async def get(self, tenant_id: str, kind: str, ident: str) -> dict[str, Any] | None:
        params, types = self._params(tenant_id, kind, ident)

        def read() -> dict[str, Any] | None:
            with self._db.snapshot() as snap:
                rows = list(snap.execute_sql(self._key_sql(), params=params, param_types=types))
            return _json(rows[0][0]) if rows else None

        return await run_sync(read)

    async def list(self, tenant_id: str, kind: str, *, limit: int = 1000) -> list[dict[str, Any]]:
        sql = f"SELECT Doc FROM {self._table} WHERE TenantId = @tenant AND Kind = @kind ORDER BY Id LIMIT @limit"

        def read() -> list[dict[str, Any]]:
            with self._db.snapshot() as snap:
                return [_json(r[0]) for r in snap.execute_sql(
                    sql, params={"tenant": tenant_id, "kind": kind, "limit": limit},
                    param_types={"tenant": _STR, "kind": _STR, "limit": param_types.INT64})]

        return await run_sync(read)

    def _write(self, writer: Any, tenant_id: str, kind: str, ident: str, doc: Mapping[str, Any]) -> None:
        writer.insert_or_update(self._table, columns=DIRECTORY_COLUMNS,
                                values=[[tenant_id, kind, ident, JsonObject(dict(doc)), spanner.COMMIT_TIMESTAMP]])

    async def put(self, tenant_id: str, kind: str, ident: str, doc: Mapping[str, Any]) -> None:
        def write() -> None:
            with self._db.batch() as batch:
                self._write(batch, tenant_id, kind, ident, doc)

        await run_sync(write)

    async def update(self, tenant_id: str, kind: str, ident: str,
                     fn: Callable[[dict[str, Any] | None], Mapping[str, Any] | None]) -> dict[str, Any] | None:
        params, types = self._params(tenant_id, kind, ident)

        def tx(transaction: Any) -> dict[str, Any] | None:
            rows = list(transaction.execute_sql(self._key_sql(), params=params, param_types=types))
            new = fn(_json(rows[0][0]) if rows else None)
            if new is None:
                transaction.delete(self._table, KeySet(keys=[[tenant_id, kind, ident]]))
                return None
            self._write(transaction, tenant_id, kind, ident, new)
            return dict(new)

        return await run_sync(self._db.run_in_transaction, tx)

    async def delete(self, tenant_id: str, kind: str, ident: str) -> bool:
        existed: list[bool] = []

        def gone(current: dict[str, Any] | None) -> None:
            existed.append(current is not None)
            return None

        await self.update(tenant_id, kind, ident, gone)
        return bool(existed and existed[-1])


def build_store(settings: Any, ctx: Any) -> SpannerMemoryStore:
    return SpannerMemoryStore(_database(settings, ctx), settings.google.spanner_table)


def build_index(settings: Any, ctx: Any) -> SpannerVectorIndex:
    g = settings.google
    return SpannerVectorIndex(_database(settings, ctx), g.spanner_table, g.spanner_vector_index,
                              settings.embedding.dimensions, g.spanner_search, g.spanner_num_leaves_to_search)


def build_events(settings: Any, ctx: Any) -> SpannerEventLog:
    return SpannerEventLog(_database(settings, ctx), settings.google.spanner_events_table)


def build_directory(settings: Any, ctx: Any) -> SpannerDirectory:
    return SpannerDirectory(_database(settings, ctx), settings.google.spanner_directory_table)
