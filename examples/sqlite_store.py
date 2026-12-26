"""Worked example: a custom MemoryStore adapter backed by stdlib SQLite.

Shows the full recipe for adding a backend to Everstate:
  1. implement the port (here `everstate.ports.MemoryStore`): async methods, tenant-bound
  2. prove it with the contract kit: `await everstate.testing.check_store(store)` and
     `check_store_concurrency(store)` (atomic supersession and read-modify-write)
  3. register a factory under a name
  4. select it by configuration: EVERSTATE_STORE=sqlite (+ EVERSTATE_SQLITE_PATH)

    import examples.sqlite_store            # registers "sqlite"
    es = Everstate.from_settings(Settings(profile="local", store="sqlite"))
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
from typing import Any, Callable, Sequence

from everstate.domain import Memory, MemoryKind, MemoryStatus, Scope, VersionedWrite, plan_versioned_write
from everstate.registry import registry

SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
  tenant_id TEXT NOT NULL, id TEXT NOT NULL, scope TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL,
  status TEXT NOT NULL, updated_at REAL NOT NULL, expires_at REAL, doc TEXT NOT NULL,
  PRIMARY KEY (tenant_id, id)
);
CREATE INDEX IF NOT EXISTS memories_by_key ON memories (tenant_id, scope, key, status);
CREATE INDEX IF NOT EXISTS memories_by_time ON memories (tenant_id, updated_at DESC);
"""


class SQLiteMemoryStore:
    def __init__(self, path: str = ":memory:") -> None:
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)  # explicit transactions
        self._db.executescript(SCHEMA)
        self._lock = asyncio.Lock()   # sqlite3 connections are not safe for concurrent use

    async def _run(self, fn: Any) -> Any:
        async with self._lock:
            return await asyncio.to_thread(fn)

    @staticmethod
    def _row(m: Memory) -> tuple:
        return (m.tenant_id, m.id, m.scope.key, m.kind.value, m.key, m.status.value, m.updated_at, m.expires_at,
                json.dumps(m.to_dict(include_embedding=True)))

    def _load(self, sql: str, args: Sequence[Any]) -> list[Memory]:
        return [m for (doc,) in self._db.execute(sql, args).fetchall()
                if not (m := Memory.from_dict(json.loads(doc))).expired]

    async def put(self, memory: Memory) -> None:
        await self.put_many([memory])

    async def put_many(self, memories: Sequence[Memory]) -> None:
        rows = [self._row(m) for m in memories]

        def write() -> None:
            self._db.executemany("INSERT OR REPLACE INTO memories VALUES (?,?,?,?,?,?,?,?,?)", rows)

        await self._run(write)

    async def write_versioned(self, memory: Memory, *, expect: MemoryStatus | None = None) -> VersionedWrite:
        # One SQLite transaction; the asyncio lock (and SQLite's own locking for other
        # processes via BEGIN IMMEDIATE) makes read-plan-write atomic.
        def tx() -> VersionedWrite:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                current = self._load("SELECT doc FROM memories WHERE tenant_id = ? AND id = ?",
                                     (memory.tenant_id, memory.id))
                active = self._load("SELECT doc FROM memories WHERE tenant_id = ? AND scope = ? AND key = ? "
                                    "AND status = 'active'", (memory.tenant_id, memory.scope.key, memory.key))
                outcome, writes = plan_versioned_write(memory, active, current[0] if current else None, expect)
                self._db.executemany("INSERT OR REPLACE INTO memories VALUES (?,?,?,?,?,?,?,?,?)",
                                     [self._row(m) for m in writes])
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
            return outcome

        return await self._run(tx)

    async def update_many(self, tenant_id: str, ids: Sequence[str],
                          fn: Callable[[Memory], Memory | None]) -> list[Memory]:
        ids = list(dict.fromkeys(ids))
        if not ids:
            return []
        marks = ",".join("?" * len(ids))

        def tx() -> list[Memory]:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                rows = {m.id: m for m in self._load(
                    f"SELECT doc FROM memories WHERE tenant_id = ? AND id IN ({marks})", (tenant_id, *ids))}
                changed = [new for i in ids if i in rows and (new := fn(rows[i])) is not None]
                self._db.executemany("INSERT OR REPLACE INTO memories VALUES (?,?,?,?,?,?,?,?,?)",
                                     [self._row(m) for m in changed])
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
            return changed

        return await self._run(tx)

    async def get_many(self, tenant_id: str, ids: Sequence[str]) -> list[Memory]:
        if not ids:
            return []
        marks = ",".join("?" * len(ids))

        def read() -> list[str]:
            cur = self._db.execute(
                f"SELECT id, doc FROM memories WHERE tenant_id = ? AND id IN ({marks}) "
                "AND (expires_at IS NULL OR expires_at > ?)", (tenant_id, *ids, time.time()))
            return dict(cur.fetchall())

        docs = await self._run(read)
        return [Memory.from_dict(json.loads(docs[i])) for i in ids if i in docs]

    async def find(self, tenant_id: str, *, scopes: Sequence[Scope] | None = None,
                   statuses: Sequence[MemoryStatus] | None = None, kinds: Sequence[MemoryKind] | None = None,
                   key: str | None = None, limit: int = 100) -> list[Memory]:
        where, args = ["tenant_id = ?", "(expires_at IS NULL OR expires_at > ?)"], [tenant_id, time.time()]
        for column, values in (("scope", [s.key for s in scopes or []]), ("status", [s.value for s in statuses or []]),
                               ("kind", [k.value for k in kinds or []])):
            if values:
                where.append(f"{column} IN ({','.join('?' * len(values))})")
                args += values
        if key is not None:
            where.append("key = ?")
            args.append(key)
        sql = f"SELECT doc FROM memories WHERE {' AND '.join(where)} ORDER BY updated_at DESC LIMIT ?"
        rows = await self._run(lambda: self._db.execute(sql, (*args, limit)).fetchall())
        return [Memory.from_dict(json.loads(doc)) for (doc,) in rows]

    async def delete(self, tenant_id: str, ids: Sequence[str]) -> int:
        if not ids:
            return 0
        marks = ",".join("?" * len(ids))

        def remove() -> int:
            return self._db.execute(f"DELETE FROM memories WHERE tenant_id = ? AND id IN ({marks})",
                                        (tenant_id, *ids)).rowcount

        return await self._run(remove)


@registry.register("store", "sqlite")
def build_sqlite_store(settings: Any, ctx: Any) -> SQLiteMemoryStore:
    store = SQLiteMemoryStore(os.environ.get("EVERSTATE_SQLITE_PATH", "everstate.db"))
    ctx.on_close(lambda: asyncio.to_thread(store._db.close))
    return store
