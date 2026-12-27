"""Everstate: the engine API (trusted, tenant-bound).

    async with Everstate.from_env() as es:
        await es.remember(tenant, actor, scope=Scope.parse("user:ada"), key="favorite_language",
                          content="Ada's favorite language is Python.", kind=MemoryKind.PREFERENCE)
        result = await es.recall(tenant, "what language should I use?", scopes=es.scopes(user="ada"))
        prompt_context = result.context_block()

The engine trusts its caller for *who* is acting: it enforces tenant boundaries and the
memory lifecycle, not per-user permissions. Untrusted callers (HTTP, MCP, agent tools) go
through `everstate.service.MemoryService`, which authorizes every call first.

Lifecycle of knowledge
----------------------
observe()       append raw activity (chat turns, tool calls) to the event log
remember()      write a memory directly; atomic supersession of older versions
consolidate()   a user's events -> grounded, gated PROPOSED memories (quarantine)
promote()       accept proposals -> ACTIVE, superseding older versions (atomic, once only)
reject()        close proposals without making them recallable
recall()        ranked, scope-arbitrated retrieval with an explanation trace
feedback()      outcome signal -> per-memory utility posterior that re-weights recall
forget()        delete a memory, its older versions, its source events and cached vectors
end_session()   consolidate a session's activity; its working memory expires on its own
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import time
import uuid
from dataclasses import replace
from typing import Any, Mapping, Sequence

from everstate.config import Settings, min_similarity_for
from everstate.container import build_runtime
from everstate.domain.checkpoint import CHECKPOINT_KIND, Checkpoint, checkpoint_id, claim, commit, release
from everstate.domain import (
    Conflict, DeletionReceipt, Event, Memory, MemoryKind, MemoryStatus, NotFound, Provenance, RecallQuery,
    RecallResult, Scope, ScopeLevel, ScoredMemory, Suppressed, TenantViolation,
)
from everstate.pipeline import (
    ConsolidationState, Pipeline, RecallState, RememberState, build_consolidation_pipeline,
    build_recall_pipeline, build_remember_pipeline,
)
from everstate.pipeline.consolidate import CONSOLIDATION_EVENT, SYSTEM_PROMPT
from everstate.ports import IndexEntry
from everstate.runtime import Runtime, dumps

log = logging.getLogger("everstate.engine")


def _ms_since(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 3)


class Everstate:
    """Pass custom pipelines to adapt behaviour without forking the engine, e.g.

        recall = build_recall_pipeline().insert_after("score", MyReranker())
        es = Everstate(build_runtime(settings), recall=recall)
    """

    def __init__(self, runtime: Runtime, *, recall: Pipeline | None = None, remember: Pipeline | None = None,
                 consolidate: Pipeline | None = None) -> None:
        self.rt = runtime
        self._recall = recall or build_recall_pipeline()
        self._remember = remember or build_remember_pipeline()
        self._consolidate = consolidate or build_consolidation_pipeline()

    @property
    def pipelines(self) -> dict[str, Pipeline]:
        return {"recall": self._recall, "remember": self._remember, "consolidate": self._consolidate}

    # ------------------------------------------------------------------ construction
    @classmethod
    def from_settings(cls, settings: Settings) -> "Everstate":
        return cls(build_runtime(settings))

    @classmethod
    def from_env(cls) -> "Everstate":
        return cls(build_runtime(Settings.from_env()))

    async def __aenter__(self) -> "Everstate":
        await self.rt.index.ensure()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self.rt.aclose()

    async def health(self) -> Mapping[str, Any]:
        return await self.rt.health()

    def describe(self) -> dict[str, Any]:
        floor, source = min_similarity_for(self.rt.embedder.model_id, self.rt.settings.recall.min_similarity)
        return {
            "adapters": self.rt.settings.describe(),
            "ephemeral": self.rt.settings.ephemeral_ports(),
            "non_durable": self.rt.settings.non_durable_ports(),
            "stand_ins": self.rt.settings.stand_in_ports(),
            "embedding": {"model": self.rt.embedder.model_id, "dimensions": self.rt.embedder.dimensions},
            "llm": self.rt.llm.model_id,
            "pipelines": [p.describe() for p in (self._remember, self._recall, self._consolidate)],
            "consolidation_prompt": SYSTEM_PROMPT,
            "recall_weights": {
                **self.rt.settings.recall.model_dump(
                    include={"w_similarity", "w_recency", "w_confidence", "w_utility", "half_life_days"}),
                "min_similarity": floor, "min_similarity_source": source,
            },
        }

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def scopes(*, org: str | None = None, team: str | None = None, agent: str | None = None,
               user: str | None = None, session: str | None = None) -> list[Scope]:
        pairs = [(ScopeLevel.ORG, org), (ScopeLevel.TEAM, team), (ScopeLevel.AGENT, agent),
                 (ScopeLevel.USER, user), (ScopeLevel.SESSION, session)]
        return [Scope(level, ident) for level, ident in pairs if ident]

    @staticmethod
    def _guard(tenant_id: str, memories: Sequence[Memory]) -> None:
        if any(m.tenant_id != tenant_id for m in memories):
            raise TenantViolation("memory belongs to a different tenant")

    async def _append(self, event: Event) -> None:
        """Audit events must not turn a committed write into a reported failure."""
        try:
            await self.rt.events.append(event)
        except Exception:  # noqa: BLE001
            log.exception("could not append %s event", event.kind)

    async def _run_remember(self, tenant_id: str, state: RememberState) -> RememberState:
        try:
            state = await self._remember.run(state)
        finally:
            # A failure after a partial commit must still invalidate cached recalls.
            if state.written or state.superseded:
                await self.rt.bump_generation(tenant_id)
        if state.errors:   # some slots failed; the committed ones were indexed and invalidated above
            raise state.errors[0]
        return state

    # ------------------------------------------------------------------ write path
    async def remember(
        self,
        tenant_id: str,
        actor: str,
        *,
        scope: Scope,
        key: str,
        content: str,
        kind: MemoryKind = MemoryKind.FACT,
        confidence: float = 1.0,
        session_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        source: str = "api",
        status: MemoryStatus = MemoryStatus.ACTIVE,
    ) -> Memory:
        memory = Memory(tenant_id=tenant_id, scope=scope, kind=kind, key=key, content=content, confidence=confidence,
                        provenance=Provenance(source=source, actor=actor, session_id=session_id),
                        metadata=dict(metadata or {}), status=status)
        (stored,) = await self.remember_many(tenant_id, actor, [memory])
        return stored

    async def remember_many(self, tenant_id: str, actor: str, memories: Sequence[Memory]) -> list[Memory]:
        """Write memories; returns, per input and in order, the stored row or the identical
        ACTIVE row it deduplicated to."""
        self._guard(tenant_id, memories)
        state = await self._run_remember(tenant_id, RememberState(rt=self.rt, actor=actor, incoming=list(memories)))
        return state.results

    async def observe(self, tenant_id: str, actor: str, text: str, *, session_id: str | None = None,
                      scope: Scope | None = None, role: str = "user", **payload: Any) -> Event:
        days = self.rt.settings.retention.observation_days
        now = time.time()
        event = Event(tenant_id=tenant_id, kind="observation", actor=actor, scope=scope, session_id=session_id,
                      payload={"text": text, "role": role, **payload}, ts=now,
                      expires_at=now + days * 86400 if days > 0 else None)
        await self.rt.events.append(event)
        return event

    # ------------------------------------------------------------------ read path
    async def recall(
        self,
        tenant_id: str,
        text: str,
        *,
        scopes: Sequence[Scope] = (),
        k: int | None = None,
        kinds: Sequence[MemoryKind] | None = None,
        min_similarity: float = 0.0,
        use_cache: bool = True,
    ) -> RecallResult:
        # latency_ms is the whole call up to the audit append: cache lookup, validation of a hit,
        # the pipeline and the cache write. stages_ms holds only work done by *this* call, so a
        # cache hit never reports the timings of the computation that filled the entry.
        started = time.perf_counter()
        query = RecallQuery(tenant_id=tenant_id, text=text, scopes=tuple(scopes), k=k or self.rt.settings.recall.k,
                            kinds=tuple(kinds) if kinds else None, min_similarity=min_similarity)
        stages: dict[str, float] = {}
        cache_key = None
        if use_cache:
            cache_key = await self._recall_cache_key(query)
            raw = await self.rt.cache.get(cache_key)
            stages["cache_lookup"] = _ms_since(started)
            if raw:
                validating = time.perf_counter()
                cached = self._from_cache(query, raw)
                valid = await self._cache_still_valid(cached)
                stages["cache_validate"] = _ms_since(validating)
                if valid:
                    return replace(cached, latency_ms=_ms_since(started),
                                   trace={"stages_ms": stages, "validated": len(cached.memories) + len(cached.suppressed)})

        state = await self._recall.run(RecallState(query=query, rt=self.rt))
        stages.update(state.trace)
        result = RecallResult(
            query=query, memories=tuple(state.scored), suppressed=tuple(state.suppressed),
            trace={"stages_ms": stages, "candidates": len(state.hits), "hydrated": len(state.memories)},
        )
        if cache_key:
            storing = time.perf_counter()
            await self.rt.cache.set(cache_key, self._to_cache(result), ttl_seconds=self._cache_ttl(result))
            stages["cache_store"] = _ms_since(storing)
        result = replace(result, latency_ms=_ms_since(started))
        await self._append(Event(
            tenant_id=tenant_id, kind="recall", actor="system",
            payload={"query_sha": hashlib.sha256(text.encode()).hexdigest()[:16],
                     "memory_ids": [m.memory.id for m in result.memories], "latency_ms": result.latency_ms},
        ))
        return result

    def _cache_ttl(self, result: RecallResult) -> int:
        """Never cache a result longer than its first memory lives (session working memory)."""
        ttl = float(self.rt.settings.recall.cache_ttl_seconds)
        expiries = [m.expires_at for m in (*(sm.memory for sm in result.memories), *(x.memory for x in result.suppressed))
                    if m.expires_at is not None]
        if expiries:
            ttl = min(ttl, min(expiries) - time.time())
        return max(1, math.floor(ttl))

    async def _cache_still_valid(self, cached: RecallResult) -> bool:
        """A cached recall is served only if every memory in it, returned or suppressed, is still
        ACTIVE, unexpired and stored unchanged in the same scope. Suppressed memories count too:
        the explanation carries their full content. This makes the cache safe even when
        invalidation fails (e.g. the generation bump was lost while Redis was unhealthy): a
        deleted, superseded or expired memory is never served from cache, not even as an
        explanation. A memory written since the entry was cached can still be missing until the
        entry's TTL ends."""
        memories = [*(sm.memory for sm in cached.memories), *(s.memory for s in cached.suppressed)]
        if any(m.expired for m in memories):
            return False
        if not memories:
            return True
        rows = {m.id: m for m in await self.rt.store.get_many(cached.query.tenant_id, [m.id for m in memories])}
        return all((row := rows.get(m.id)) is not None and row.status is MemoryStatus.ACTIVE and not row.expired
                   and row.scope == m.scope and row.version == m.version and row.content == m.content
                   for m in memories)

    async def _recall_cache_key(self, q: RecallQuery) -> str:
        """Everything that shapes a result is in the key: the query, the embedding model and the
        recall settings in force (effective relevance floor, weights, candidate pool). A changed
        floor, or another instance configured differently on the same cache, therefore never
        serves an entry computed under other rules."""
        gen = await self.rt.generation(q.tenant_id)
        cfg = self.rt.settings.recall
        rules = [self.rt.min_similarity, cfg.w_similarity, cfg.w_recency, cfg.w_confidence, cfg.w_utility,
                 cfg.half_life_days, cfg.candidate_multiplier]
        sig = json.dumps([q.text, sorted(s.key for s in q.scopes), q.k, [k.value for k in q.kinds or []],
                          q.min_similarity, self.rt.embedder.model_id, rules], separators=(",", ":"))
        return f"recall:{q.tenant_id}:{gen}:{hashlib.sha256(sig.encode()).hexdigest()}"

    @staticmethod
    def _to_cache(result: RecallResult) -> bytes:
        return dumps({
            "memories": [{"m": sm.memory.to_dict(), "score": sm.score, "sim": sm.similarity,
                          "parts": dict(sm.components)} for sm in result.memories],
            "suppressed": [{"m": s.memory.to_dict(), "winner": s.winner_id, "reason": s.reason}
                           for s in result.suppressed],
        })

    @staticmethod
    def _from_cache(query: RecallQuery, raw: bytes) -> RecallResult:
        data = json.loads(raw)
        return RecallResult(
            query=query,
            memories=tuple(ScoredMemory(Memory.from_dict(x["m"]), x["score"], x["sim"], x["parts"]) for x in data["memories"]),
            suppressed=tuple(Suppressed(Memory.from_dict(x["m"]), x["winner"], x["reason"]) for x in data["suppressed"]),
            cache_hit=True,
        )

    # ------------------------------------------------------------------ learning loop
    async def consolidate(self, tenant_id: str, actor: str, *, target: Scope,
                          session_ids: Sequence[str | None] = (None,),
                          min_confidence: float = 0.6) -> ConsolidationState:
        """Turn `actor`'s own observations in `session_ids` into PROPOSED memories for `target`.

        Each session's checkpoint is claimed first (Conflict if another run holds it), events
        after the cursor are processed, and the cursor advances only after the proposals are
        stored. Any failure releases the claims without advancing, so the events are retried.
        """
        sessions = list(dict.fromkeys(session_ids)) or [None]
        token = uuid.uuid4().hex
        cfg = self.rt.settings.llm_settings
        lease = cfg.timeout_seconds * (cfg.retries + 1) + 60.0
        claimed: dict[str | None, Checkpoint] = {}
        try:
            for sid in sessions:
                doc = await self.rt.directory.update(
                    tenant_id, CHECKPOINT_KIND, checkpoint_id(actor, sid),
                    lambda d, sid=sid: claim(d, session_id=sid, actor=actor, token=token, lease_seconds=lease))
                claimed[sid] = Checkpoint.from_doc(sid, doc)
            state = await self._consolidate.run(ConsolidationState(
                rt=self.rt, tenant_id=tenant_id, actor=actor, target=target, session_ids=sessions,
                min_confidence=min_confidence, checkpoints=dict(claimed)))
            if state.proposals:
                state.proposals = await self.remember_many(tenant_id, actor, state.proposals)
            for mark in state.high_water.values():
                sid, checkpoint = mark["session_id"], mark["checkpoint"]
                await self.rt.directory.update(tenant_id, CHECKPOINT_KIND, checkpoint_id(actor, sid),
                                               lambda d, c=checkpoint: commit(d, token=token, checkpoint=c))
                claimed.pop(sid, None)
                if mark["events"]:
                    await self._append(Event(
                        tenant_id=tenant_id, kind=CONSOLIDATION_EVENT, actor=actor, scope=target, session_id=sid,
                        payload={"cursor_ts": checkpoint.cursor_ts, "events": mark["events"],
                                 "proposed": [p.id for p in state.proposals], "rejected": len(state.rejected),
                                 "model_id": state.model_id}))
            return state
        finally:
            for sid in claimed:   # failed or conflicted run: give the session back untouched
                try:
                    await self.rt.directory.update(tenant_id, CHECKPOINT_KIND, checkpoint_id(actor, sid),
                                                   lambda d: release(d, token=token))
                except Exception:  # noqa: BLE001 - the lease still expires on its own
                    log.exception("could not release the consolidation lease for %s", sid)

    async def end_session(self, tenant_id: str, actor: str, session_id: str, *, target: Scope,
                          min_confidence: float = 0.6) -> ConsolidationState:
        """Consolidate one session's observations into proposals for `target` (e.g. the user)."""
        return await self.consolidate(tenant_id, actor, target=target, session_ids=[session_id],
                                      min_confidence=min_confidence)

    async def proposals(self, tenant_id: str, *, scopes: Sequence[Scope] | None = None, limit: int = 100) -> list[Memory]:
        return await self.rt.store.find(tenant_id, scopes=scopes, statuses=[MemoryStatus.PROPOSED], limit=limit)

    async def promote(self, tenant_id: str, actor: str, ids: Sequence[str]) -> list[Memory]:
        """Promote PROPOSED memories. Each promotion is atomic and happens at most once: a proposal
        that was promoted or rejected concurrently is skipped (Conflict if nothing was promoted)."""
        rows = await self.rt.store.get_many(tenant_id, ids)
        self._guard(tenant_id, rows)
        pending = [m for m in rows if m.status is MemoryStatus.PROPOSED]
        if not pending:
            raise NotFound("no pending proposals among the given ids")
        promoted = [m.evolve(status=MemoryStatus.ACTIVE,
                             metadata={**m.metadata, "promoted_by": actor, "promoted_at": time.time()})
                    for m in pending]
        state = await self._run_remember(tenant_id, RememberState(rt=self.rt, actor=actor, incoming=promoted,
                                                                  expect=MemoryStatus.PROPOSED))
        if state.conflicts and not state.results:
            raise Conflict("the proposals were already promoted or rejected")
        return state.results

    async def reject(self, tenant_id: str, actor: str, ids: Sequence[str], reason: str = "") -> int:
        def close(m: Memory) -> Memory | None:
            if m.status is not MemoryStatus.PROPOSED:
                return None
            return m.evolve(status=MemoryStatus.REJECTED,
                            metadata={**m.metadata, "rejected_by": actor, "reason": reason, "rejected_at": time.time()})

        rejected = await self.rt.store.update_many(tenant_id, ids, close)
        if rejected:
            await self._append(Event(tenant_id=tenant_id, kind="proposal.rejected", actor=actor,
                                     payload={"memory_ids": [m.id for m in rejected], "reason": reason}))
        return len(rejected)

    async def feedback(self, tenant_id: str, actor: str, memory_ids: Sequence[str], *, helpful: bool) -> list[Memory]:
        field = "helpful" if helpful else "unhelpful"

        def bump(m: Memory) -> Memory:
            u = dict(m.metadata.get("utility") or {})
            u[field] = int(u.get(field, 0)) + 1
            return m.evolve(metadata={**m.metadata, "utility": u}, updated_at=m.updated_at)

        updated = await self.rt.store.update_many(tenant_id, memory_ids, bump)
        if updated:
            await self.rt.bump_generation(tenant_id)
            await self._append(Event(tenant_id=tenant_id, kind="feedback", actor=actor,
                                     payload={"memory_ids": [m.id for m in updated], "helpful": helpful}))
        return updated

    async def research(self, tenant_id: str, actor: str, question: str, *, target: Scope,
                       max_findings: int = 5) -> list[Memory]:
        """Look outside memory (e.g. Gemini + Google Search) and file sourced findings as PROPOSED
        memories for `target`. Web content is never recallable until someone promotes it."""
        findings = await self.rt.researcher.research(question, max_findings=max_findings)
        proposals = [
            Memory(tenant_id=tenant_id, scope=target, kind=MemoryKind.FACT,
                   key="research_" + hashlib.sha256(f.claim.lower().encode()).hexdigest()[:12],
                   content=f.claim, confidence=f.confidence, status=MemoryStatus.PROPOSED,
                   provenance=Provenance(source="research", actor=actor, model_id=self.rt.researcher.model_id),
                   metadata={"source_url": f.source_url, "source_title": f.source_title, "question": question})
            for f in findings
        ]
        stored = await self.remember_many(tenant_id, actor, proposals) if proposals else []
        await self._append(Event(tenant_id=tenant_id, kind="research", actor=actor, scope=target,
                                 payload={"question_sha": hashlib.sha256(question.encode()).hexdigest()[:16],
                                          "proposed": [m.id for m in stored],
                                          "sources": [f.source_url for f in findings]}))
        return stored

    async def recall_or_research(self, tenant_id: str, actor: str, text: str, *, scopes: Sequence[Scope],
                                 target: Scope, min_score: float = 0.35, k: int | None = None) -> tuple[RecallResult, list[Memory]]:
        """Recall first; only when nothing clears `min_score` go to research (findings come back as proposals)."""
        result = await self.recall(tenant_id, text, scopes=scopes, k=k)
        if result.memories and result.memories[0].score >= min_score:
            return result, []
        return result, await self.research(tenant_id, actor, text, target=target)

    # ------------------------------------------------------------------ deletion
    async def lineage(self, tenant_id: str, rows: Sequence[Memory]) -> list[Memory]:
        """`rows` plus every older version of the same (scope, key).

        Older versions are found by version number, not only by walking `supersedes` pointers,
        so a chain broken by an earlier interrupted deletion cannot orphan a version."""
        found: dict[str, Memory] = {m.id: m for m in rows}
        for m in rows:
            for s in await self.rt.store.find(tenant_id, scopes=[m.scope], key=m.key, limit=10_000):
                if s.id not in found and s.status is MemoryStatus.SUPERSEDED and s.version < m.version:
                    found[s.id] = s
        return list(found.values())

    async def forget(self, tenant_id: str, actor: str, ids: Sequence[str], *, cascade: bool = True) -> DeletionReceipt:
        """Delete memories from every plane we control.

        cascade=True (default) also deletes older versions of each memory, the source events
        its provenance names, and its cached embedding vectors. The audit trail keeps a
        content-free tombstone (ids and key hashes only).

        Order matters for recovery: dependents (source events, cached vectors, index entries,
        older versions) go first and the requested memories last. If any step fails, the
        requested rows still exist, so retrying `forget` with the same ids finds and removes
        everything that is left. Every step is idempotent.
        """
        rows = await self.rt.store.get_many(tenant_id, ids)
        self._guard(tenant_id, rows)
        targets = await self.lineage(tenant_id, rows) if cascade else list(rows)
        requested = list(dict.fromkeys([*ids, *(m.id for m in rows)]))
        older = [m.id for m in targets if m.id not in set(requested)]
        planes: dict[str, int] = {}
        incomplete: list[str] = []
        try:
            if cascade:
                event_ids = sorted({e for m in targets for e in m.provenance.event_ids})
                planes["events"] = await self.rt.events.delete(tenant_id, event_ids) if event_ids else 0
                forget_vectors = getattr(self.rt.embedder, "forget", None)
                removed = await forget_vectors([m.content for m in targets]) if forget_vectors else 0
                planes["embedding_cache"] = removed or 0
                if removed is None:      # cache unreachable: cached vectors expire with their TTL
                    incomplete.append("embedding_cache")
            planes["index"] = await self.rt.index.delete(tenant_id, [*older, *requested])
            removed_older = await self.rt.store.delete(tenant_id, older) if older else 0
            planes["store"] = removed_older + await self.rt.store.delete(tenant_id, requested)
            planes["versions"] = removed_older
        finally:
            invalidated = await self.rt.bump_generation(tenant_id) is not False
        # 1 = every cached recall for the tenant became unreachable. 0 = the bump failed: cached
        # recalls are still re-validated against the store, so the deleted memory is never served,
        # but the receipt must not claim the invalidation happened.
        planes["recall_cache"] = 1 if invalidated else 0
        if not invalidated:
            incomplete.append("recall_cache")
        await self._append(Event(tenant_id=tenant_id, kind="forget", actor=actor, payload={
            "memory_ids": [*older, *requested],
            "key_hashes": sorted({hashlib.sha256(m.key.encode()).hexdigest()[:16] for m in targets}),
            "planes": planes,
            "incomplete": incomplete,
        }))
        return DeletionReceipt(tenant_id, tuple(m.id for m in targets) or tuple(ids), planes,
                               incomplete=tuple(incomplete))

    async def forget_session(self, tenant_id: str, actor: str, session_id: str) -> int:
        """Delete every event `actor` recorded in a session (observations and run markers) and its
        consolidation checkpoint, so a later session with the same id starts clean."""
        events = await self.rt.events.read(tenant_id, session_id=session_id, actor=actor, limit=100_000)
        removed = await self.rt.events.delete(tenant_id, [e.id for e in events]) if events else 0
        await self.rt.directory.delete(tenant_id, CHECKPOINT_KIND, checkpoint_id(actor, session_id))
        await self._append(Event(tenant_id=tenant_id, kind="forget.session", actor=actor,
                                 payload={"session_sha": hashlib.sha256(session_id.encode()).hexdigest()[:16],
                                          "events": removed}))
        return removed

    async def reindex(self, tenant_id: str, *, batch: int = 500) -> int:
        """Rebuild the vector index for a tenant from the store (repairs failed index writes)."""
        if self.rt.index.colocated:
            return 0
        rows = await self.rt.store.find(tenant_id, statuses=[MemoryStatus.ACTIVE], limit=1_000_000)
        entries = [IndexEntry(m.id, list(m.embedding), m.scope.key, m.kind.value, m.expires_at)
                   for m in rows if m.embedding is not None and m.embedding_model == self.rt.embedder.model_id]
        for start in range(0, len(entries), batch):
            await self.rt.index.upsert(tenant_id, entries[start:start + batch])
        return len(entries)
