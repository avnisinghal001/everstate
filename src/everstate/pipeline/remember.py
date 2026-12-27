"""Remember: candidate memories -> durable, indexed, cache-coherent memories.

    normalize → embed → persist → index → emit → invalidate

persist calls `MemoryStore.write_versioned` once per memory. The store atomically reads the
ACTIVE rows for (tenant, scope, key) and applies the shared supersession rules
(`everstate.domain.plan_versioned_write`): an identical ACTIVE memory makes the write a no-op,
a different one is superseded (kept for audit) and the new row becomes version n+1. Concurrent
writers therefore always leave exactly one ACTIVE version.

index runs after the store commits. The store stays the source of truth: recall re-checks
every index hit against the store, so a failed or stale index write can only hide a memory
(repairable with `Everstate.reindex`), never show a superseded, deleted or foreign one.
Index failures are retried, then recorded in `index_errors` and an `index.repair_needed` event.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from everstate.domain import Conflict, Event, Memory, MemoryStatus, ScopeLevel
from everstate.ports import EmbedTask, IndexEntry
from everstate.runtime import Runtime
from everstate.serving import call_with_retries

from .core import Pipeline, StageState

log = logging.getLogger("everstate.remember")
MAX_PARALLEL_WRITES = 16   # bounded: each write holds a backend connection / transaction


@dataclass
class RememberState(StageState):
    rt: Runtime = None   # type: ignore[assignment]
    actor: str = ""
    incoming: list[Memory] = field(default_factory=list)
    expect: MemoryStatus | None = None                        # precondition, e.g. PROPOSED when promoting
    results: list[Memory] = field(default_factory=list)       # one per incoming, same order
    written: list[Memory] = field(default_factory=list)       # rows created or promoted
    superseded: list[Memory] = field(default_factory=list)    # rows marked SUPERSEDED
    duplicates: list[Memory] = field(default_factory=list)    # existing rows returned instead
    conflicts: list[str] = field(default_factory=list)        # ids whose `expect` precondition failed
    errors: list[BaseException] = field(default_factory=list) # failed slots; raised after the pipeline
    index_errors: list[str] = field(default_factory=list)


class Normalize:
    name = "normalize"

    async def __call__(self, s: RememberState) -> RememberState:
        ttl = s.rt.settings.recall.session_ttl_seconds
        out = []
        for m in s.incoming:
            content = " ".join(m.content.split())
            key = m.key.strip()
            if not content:
                raise ValueError("memory content is empty")
            if not key:
                raise ValueError("memory key is empty")
            changes: dict = {"content": content, "confidence": min(1.0, max(0.0, m.confidence)), "key": key,
                             "updated_at": m.updated_at}
            if m.scope.level is ScopeLevel.SESSION and m.expires_at is None:
                changes["expires_at"] = time.time() + ttl
            out.append(m.evolve(**changes))
        s.incoming = out
        return s


class Embed:
    name = "embed"

    async def __call__(self, s: RememberState) -> RememberState:
        model = s.rt.embedder.model_id
        todo = [i for i, m in enumerate(s.incoming) if m.embedding is None or m.embedding_model != model]
        if todo:
            vectors = await s.rt.embedder.embed([s.incoming[i].content for i in todo], task=EmbedTask.DOCUMENT)
            for i, vec in zip(todo, vectors):
                s.incoming[i] = s.incoming[i].evolve(embedding=vec, embedding_model=model,
                                                     updated_at=s.incoming[i].updated_at)
        return s


class Persist:
    name = "persist"

    async def __call__(self, s: RememberState) -> RememberState:
        # Memories for different (scope, key) slots cannot conflict, so their transactions run
        # concurrently; writes to the same slot stay in input order (later input = newer version).
        groups: dict[tuple[str, str, str], list[int]] = {}
        for i, m in enumerate(s.incoming):
            groups.setdefault((m.tenant_id, m.scope.key, m.key), []).append(i)
        outcomes: dict[int, Any] = {}
        gate = asyncio.Semaphore(MAX_PARALLEL_WRITES)

        async def write_group(indexes: list[int]) -> None:
            for i in indexes:
                m = s.incoming[i]
                try:
                    async with gate:
                        outcomes[i] = await s.rt.store.write_versioned(m, expect=s.expect)
                except Conflict:
                    if s.expect is None:
                        raise
                    outcomes[i] = None   # e.g. already promoted or rejected by someone else

        results = await asyncio.gather(*(write_group(ix) for ix in groups.values()), return_exceptions=True)
        for i in sorted(outcomes):   # record everything that committed, even if another group failed
            outcome = outcomes[i]
            if outcome is None:
                s.conflicts.append(s.incoming[i].id)
                continue
            s.results.append(outcome.result)
            if outcome.written is not None:
                s.written.append(outcome.written)
            if outcome.duplicate is not None:
                s.duplicates.append(outcome.duplicate)
            s.superseded += outcome.superseded
        # A failed slot must not strand the slots that committed: record the error and let the
        # remaining stages index, invalidate and audit them; the engine raises it afterwards.
        s.errors += [r for r in results if isinstance(r, BaseException)]
        return s


class Index:
    name = "index"

    async def __call__(self, s: RememberState) -> RememberState:
        idx = s.rt.index
        if idx.colocated:
            return s
        by_tenant: dict[str, list[IndexEntry]] = {}
        for m in s.written:
            if m.status is MemoryStatus.ACTIVE and m.embedding is not None:
                by_tenant.setdefault(m.tenant_id, []).append(
                    IndexEntry(m.id, list(m.embedding), m.scope.key, m.kind.value, m.expires_at))
        stale: dict[str, list[str]] = {}
        for m in s.superseded:
            stale.setdefault(m.tenant_id, []).append(m.id)
        for tenant, entries in by_tenant.items():
            await self._attempt(s, tenant, "upsert", lambda t=tenant, e=entries: idx.upsert(t, e),
                                [e.memory_id for e in entries])
        for tenant, ids in stale.items():
            await self._attempt(s, tenant, "delete", lambda t=tenant, i=ids: idx.delete(t, i), ids)
        return s

    @staticmethod
    async def _attempt(s: RememberState, tenant: str, op: str, fn, ids: list[str]) -> None:  # noqa: ANN001
        try:
            await call_with_retries(fn, timeout=10.0, retries=2, base_delay=0.1, what=f"index.{op}")
        except Exception as exc:  # noqa: BLE001 - the store already committed; record and continue
            log.error("index %s failed for %s (run reindex to repair): %s", op, ids, exc)
            s.index_errors.append(f"{op}: {exc}")
            try:
                await s.rt.events.append(Event(tenant_id=tenant, kind="index.repair_needed", actor="system",
                                               payload={"op": op, "memory_ids": ids, "error": str(exc)[:300]}))
            except Exception:  # noqa: BLE001
                log.exception("could not record index repair event")


class Emit:
    name = "emit"

    async def __call__(self, s: RememberState) -> RememberState:
        gate = asyncio.Semaphore(MAX_PARALLEL_WRITES)

        async def emit(m: Memory) -> None:
            async with gate:
                try:
                    await s.rt.events.append(Event(
                    tenant_id=m.tenant_id, kind="memory.written", actor=s.actor, scope=m.scope,
                    session_id=m.provenance.session_id,
                    payload={"memory_id": m.id, "key": m.key, "status": m.status.value, "supersedes": m.supersedes,
                             "version": m.version},
                    ))
                except Exception:  # noqa: BLE001 - the memory is committed; losing its audit line must not fail it
                    log.exception("could not record memory.written for %s", m.id)

        await asyncio.gather(*(emit(m) for m in s.written))
        return s


class Invalidate:
    name = "invalidate"

    async def __call__(self, s: RememberState) -> RememberState:
        for tenant in {m.tenant_id for m in [*s.written, *s.superseded]}:
            await s.rt.bump_generation(tenant)
        return s


def build_remember_pipeline() -> Pipeline[RememberState]:
    return Pipeline("remember", Normalize(), Embed(), Persist(), Index(), Invalidate(), Emit())
