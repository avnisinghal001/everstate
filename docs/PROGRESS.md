# Unification progress

Branch: `unify/single-engine` (local repository; `main` holds the untouched baseline snapshot).
Plan: `docs/audit/MIGRATION_PLAN.md` (revision 2).

| Phase | Status |
|---|---|
| 0. Revised migration plan | done |
| 1. Core correctness and security | in progress |
| 2. Unified integrations | pending |
| 3. Legacy removal and cleanup | pending |
| 4. Testing, benchmarking and validation | pending |
| 5. Documentation | pending |

## Log

### Phase 1: core correctness and security — done

Changes (engine `src/everstate`):

| Audit finding | Fix | Regression test |
|---|---|---|
| ENG-01 concurrent writers both ACTIVE | `MemoryStore.write_versioned` + pure `domain/versioning.py:plan_versioned_write`, atomic per adapter (asyncio lock, Redis WATCH/MULTI, Spanner read-write transaction) | `testing.py:check_store_concurrency` (12 concurrent writers → 1 ACTIVE, versions 1..N) on memory, Redis 8, Spanner emulator, SQLite example; `test_service.py::test_concurrent_writes_leave_one_active_version` |
| Double promotion / promote-after-reject | `write_versioned(expect=PROPOSED)` raises `Conflict` | `test_service.py::test_concurrent_promotion_happens_once` |
| Lost feedback updates | `MemoryStore.update_many` atomic read-modify-write | `test_concurrent_feedback_loses_no_votes`, contract kit |
| ENG-02/03 store–index divergence, replication failures | `ReplicatedStore` removed; `gcp` uses colocated Spanner exact KNN; recall `hydrate` re-validates every hit against the store; failed index writes retried, recorded (`index.repair_needed`) and repaired by `reindex` | `test_resilience.py::test_failed_index_write_never_leaks_and_reindex_repairs`, `test_stale_index_entries_are_filtered_by_the_store` |
| Cache invalidation | random generation tokens (no counter rollback); invalidation in `finally` after partial commits; `SafeCache` fails open | `test_lost_generation_key_cannot_resurrect_stale_recalls`, `test_a_dead_cache_degrades_to_misses` |
| ENG-12 incomplete deletion | `forget` cascades to older versions, quoted source events, embedding-cache entries; content-free tombstone; `forget_session` | `test_forget_cascades_to_versions_sources_and_caches`, `test_forget_session_removes_events_and_working_memory`, emulator test |
| ENG-09 / V2-01 cross-user consolidation and unchecked scopes | server-namespaced session ids, consolidation filtered by actor, `policy.authorize` + `MemoryService` | `test_policy.py` (full matrix), `test_consolidation_reads_only_the_callers_own_events`, `test_team_and_agent_scopes_require_membership` |
| V2-03 shared `gmail.com` tenant | personal tenant unless the domain is in `EVERSTATE_ORG_DOMAINS` | `test_policy.py::test_identity_and_tenant_resolution` |
| Idempotency of consolidation | per-(actor, session) high-water mark; retries after success are no-ops, after failure redo the work | `test_consolidation_is_incremental_and_idempotent`, `test_llm_failure_during_consolidation_leaves_events_for_a_retry` |
| ENG-16 no LLM timeouts/retries | `ResilientLLM` / `ResilientEmbedder` (timeout + jittered retries on transient errors only) | `test_retries_only_transient_failures` |
| Assistant output used as evidence | grounding only against user-authored events | `test_assistant_turns_are_never_evidence` |
| OPS-01 in-memory profile on Cloud Run | `Settings.check_deployable` refuses ephemeral adapters when `K_SERVICE` is set | `test_architecture.py::test_cloud_run_refuses_ephemeral_adapters` |
| BigQuery events cannot be deleted (R3) | `SpannerEventLog`; BigQuery adapter removed | emulator `check_events` |

Removed adapters: Firestore store/index, Vertex Vector Search index (untested and unverifiable
against the new transactional contract), BigQuery event log, `ReplicatedStore`.

Bugs found by running against real backends (not visible with fakes):
- Redis 8 / redis-py 8 return `FT.SEARCH` as a RESP3 map; the index parser assumed RESP2 and crashed.
- `EverstateDirectory.UpdatedAt` lacked `allow_commit_timestamp` (Spanner emulator rejected the write).

Verification (2026-12-25):
- `pytest tests/everstate` in-process only: 67 passed, 44 skipped (Redis/emulator/Ollama/vector DB tests skip).
- With Redis 8.2 (Docker, db 0) and the Cloud Spanner emulator: **107 passed, 4 skipped** (Ollama ×2, Qdrant, Pinecone live).
