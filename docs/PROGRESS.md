# Unification progress

Branch: `unify/single-engine` (remote `origin`; not merged, not deployed).
Plan: `docs/audit/MIGRATION_PLAN.md` (revision 2).

| Phase | Status | Commits |
|---|---|---|
| 0. Revised migration plan | done | `b2d7e2a`, `da39d66` |
| 1. Core correctness and security | done | `871c7c3`, `76cb045` |
| 2. Unified integrations | done | `a2a8554`, `dbf596a` |
| 3. Legacy removal and cleanup | done | `4efa60a` |
| 4. Testing, benchmarking and validation | done (with the gaps listed below) | `9617faf` |
| 5. Documentation | done | `2418176`, `41b4df0` |
| 6. Independent review fixes | done | `aafa861` (details under "Review fixes") |
| 7. Codebase cleanup and maintainability | done | `391dfaf` … `500c854`; see `CLEANUP_REPORT.md` |
| 7a. Phase 7 review fixes | done | `da6e56a` … `c66b813`; see "Phase 7 review fixes" |
| 7b. Manual-testing fixes (Redis + Ollama EmbeddingGemma) | done | `6696b3f`; see "Manual-testing fixes" |
| 7c. Release-readiness pass | done | `6700124`; see "Release-readiness pass" |
| 7d. Pre-merge cleanup | done | see "Pre-merge cleanup" |

(Commit ids are those on `origin/unify/single-engine`; an earlier version of this table listed ids
from a local history that was rebuilt before pushing.)

Latest verification, 27 Dec 2026 (details under "Pre-merge cleanup" and "Release-readiness pass"):

| Check | Result |
|---|---|
| `pytest` in-process + Redis 8.2 + Cloud Spanner emulator + Ollama EmbeddingGemma | **329 passed, 6 skipped** (in-process variants of cross-instance tests ×4; live Qdrant; live Pinecone) |
| `pytest` without Redis or the Spanner emulator (Ollama running) | 207 passed, 128 skipped |
| `pytest` with a core-only install (no Google SDK, ADK or MCP) | 193 passed, 128 skipped (26 Dec; not re-run) |
| Dashboard unit tests (`cd web && npm test`, Node 22.18+) | 4 passed |
| Fresh copy: `make install && make build && make test`, then serve | pass |
| Dashboard `tsc` + `vite build`; landing `tsc` + build | pass |
| Headless Chrome: every dashboard page and the import, System and recall journeys; landing at desktop and 390 px | pass; the only console error is the expected 401 before sign-in |
| Docker image, `terraform validate` | not re-run in this pass (last verified 25 Dec 2026) |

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
| Idempotency of consolidation | per-(actor, session) checkpoint with a `(ts, id)` cursor and a lease (revised in "Review fixes"); retries after success are no-ops, after failure redo the work | `test_consolidation_is_incremental_and_idempotent`, `test_llm_failure_during_consolidation_leaves_events_for_a_retry` |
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

### Phase 2: unified integrations — done

- `everstate/api`: one FastAPI app.
  - Authentication: Firebase session cookie, Firebase ID token, Google OIDC, IAP, hashed personal API keys,
    and the local developer login (refused on Cloud Run).
  - `/api/v2` covers every memory operation over `MemoryService`, plus SPA hosting with path-traversal protection.
  - Blocking token verification runs in a thread pool.
  - The Firebase security tests (28) were ported unchanged in intent and pass against the new app.
- `everstate/mcp`: an MCP stdio server that is a thin `/api/v2` client authenticated with an API key.
  - Memories it writes are proposals, and there is no promote tool.
  - Tested end to end over ASGI.
- `everstate/integrations/adk.py`: principal-bound tools (`recall_memory`, `save_memory` → proposal),
  an agent factory, and an ADK `BaseMemoryService` that rejects a different `user_id`.
- `everstate/cli.py`: `serve` (refuses ephemeral adapters before binding), `ddl`, `health`, `reindex`.
- The dashboard was rebuilt on `/api/v2`, keeping the design system, shell, command palette and the
  capture → activity → consolidate → review → recall flow.
  - Identity now comes from `/api/v2/me`: the old "workspace scope" dialog that let the browser choose any `user_id` is gone.
  - New panels: Review queue, Teams & agents, API keys & MCP, System.
  - Removed (simulated): Optimize/AlphaEvolve, Jobs, Categories, Ingest, Extractors, Backend write-back, Security/RBAC simulator.

Bugs found while exercising the real app:
- relative timestamps printed raw epoch numbers;
- the review count went stale after consolidation;
- `uvicorn` swallowed the startup refusal, because the lazily built app fails inside the
  lifespan, so the server still started. Fixed by validating in `serve` before binding and
  setting `lifespan="on"`.

### Phase 3: legacy removal and cleanup — done

- Deleted (about 25k lines of Python plus tests):
  - `src/ui_service` (124 legacy routes), `src/common` (Spanner client, BigQuery telemetry, offline stand-ins, crawler);
  - `src/pipeline` (Dream Harvest), `src/studio` (AlphaEvolve, eval engine, job runner), `src/evaluation`;
  - the two agent services, the legacy MCP server, six scripts, and the legacy SQL and tests.
- `pyproject.toml`: the core install is FastAPI, Redis, httpx, pydantic and cryptography. `gcp`, `adk` and
  `mcp` are optional extras. `uv.lock` was relocked and `requirements.txt` regenerated. Removed from runtime:
  `google-cloud-bigquery`, `google-cloud-aiplatform`, the direct OpenTelemetry dependencies, `python-dotenv`, `pytest-mock`.
- Model ids `gemini-3.8-flash`, `gemini-4-argon` and `gpt-6-luna` were defaults nobody could verify. They were
  removed, and `EVERSTATE_LLM_MODEL` is now required for the `gemini` and `openai_compatible` adapters.
- Terraform:
  - kept: the Spanner instance, the database and its legacy DDL, the BigQuery datasets and the legacy service account
    (none of them deleted, so no apply destroys data);
  - appended: the 8 engine DDL statements with `IF NOT EXISTS`;
  - removed: the two stateless agent services, their service accounts and IAM grants;
  - changed: the console service gets `EVERSTATE_PROFILE=gcp`, Terraform-owned env, no session affinity,
    `max_instances` as a variable, and `EVERSTATE_CACHE=none` unless `redis_url` is set (Memorystore is not provisioned).
- CI: the Python suite runs with Redis 8.2 and Spanner emulator service containers, plus a core-only install job.

### Phase 4: testing, benchmarking and validation — done

- New suites:
  - `test_policy.py`: the full scope × action × role matrix;
  - `test_service.py`: isolation, governance, concurrency, deletion, idempotency, API keys, chat, batch ordering;
  - `test_resilience.py`: dead cache, lost generation key, failed/stale index, retries, LLM outage, chunked embedding timeouts;
  - `test_api.py`: every route end to end;
  - `test_integrations.py`: MCP and ADK;
  - `test_spanner_emulator.py`: the contract kit and engine flows on Spanner.
- Benchmarks (`benchmarks/results/latest.md`) now report 95% Wilson intervals, end-to-end latency and a
  multi-replica concurrency check. Results:
  - 40 concurrent writes of one key through 4 engine replicas on one Redis leave **exactly 1 ACTIVE version**;
  - Redis retrieve p50 6.8 ms at 1k memories and 10.4 ms at 10k (hashing embedder; the laptop was shared with about a dozen unrelated containers).
- Performance problems the benchmark exposed, and their fixes:
  - Redis versioned writes read every stored version of a key. They now WATCH a per-(scope, key) active set.
  - Batches were written serially. Independent keys now run concurrently, bounded to 16. Unbounded parallelism
    briefly exhausted the Redis connection pool.
  - The embedder timeout applied to whole batches. It now applies per chunk.
- Claims corrected in the README and on the landing site:
  - "1.3 ms recall", "0.70 Recall@1", "0/3 fabricated" and "98.5% HNSW agreement" are replaced by measured
    numbers with intervals and caveats;
  - the EmbeddingGemma number is labelled as an old, un-re-measured run.

### Phase 5: documentation — done

- Rewritten: `README.md`, `docs/ARCHITECTURE.md`, `docs/ADAPTERS.md`, `CHANGELOG.md`,
  `CONTRIBUTING.md`, `SECURITY.md`, `.env.example`.
- Marked historical: the four audit documents and `docs/research/notes/codebase_audit.md`.
- Dashboard screenshots regenerated from the headless run.

## Not verified (be explicit about these before relying on them)

| Area | Status | How to verify |
|---|---|---|
| Spanner in a real project | Only the emulator was used. It checks schema, SQL and transaction semantics, but not contention, latency, row-deletion-policy timing or ANN (`APPROX_COSINE_DISTANCE`, Enterprise only) | Apply Terraform to a test project; run `test_spanner_emulator.py` with real credentials and a scratch database |
| Vertex AI embeddings and Gemini | Tested against fake SDK objects only | Set `EVERSTATE_PROFILE=gcp` and `EVERSTATE_LLM_MODEL`; run consolidation on a real session |
| Firebase Google sign-in | Token and cookie verification is unit-tested with generated keys; no real Firebase project was used | Configure `FIREBASE_*` and sign in |
| Cloud Run with several instances | Statelessness is argued from the design (no in-process state on the `gcp` profile) and the 4-replica Redis concurrency check, not observed on Cloud Run | Deploy with `max_instances>1` and run the concurrency benchmark against it |
| Semantic recall with Vertex AI or OpenAI-compatible embeddings | EmbeddingGemma was measured on the unified engine (26 Dec 2026, in-process and Redis); the other embedders were not, and their relevance floor is uncalibrated | `python -m benchmarks.run --suites quality,relevance --embedders vertex --backends local` with credentials |
| Qdrant, Pinecone | Fakes only | Set `EVERSTATE_TEST_QDRANT_URL` / Pinecone credentials |
| Legacy data | Not migrated, by decision (zero users; the legacy embeddings were unusable). The tables remain in Spanner/BigQuery | Drop them deliberately when no longer needed |

## Review fixes (independent code review of `41b4df0`)

The reviewer supplied `tests/everstate/test_everstate_review.py` (unmodified). All five tests
failed on `41b4df0` and pass now. `tests/everstate/test_review_followups.py` adds 30 edge-case tests;
20 of them fail on `41b4df0`, and the rest guard behaviour that was already correct.

| # | Finding | Root cause | Fix |
|---|---|---|---|
| 1 | Interrupted deletion leaves source events behind | `forget` deleted the memory row first and its source events last. After a failure the anchor row was gone, so a retry could not find the events | Dependents first, anchor last: events → cached vectors → index → older versions → requested rows. Older versions are found by version number, not only by `supersedes` pointers (`engine.py:forget`, `lineage`) |
| 2 | Cached recall returns expired session memories | Cache hits were returned without any check, with a TTL independent of the memories' expiry | Every hit is re-validated against the store (exists, ACTIVE, unexpired, same scope/version/content), else recomputed; the TTL is capped at the earliest expiry (`engine.py:_cache_still_valid`, `_cache_ttl`) |
| 3 | Malformed LLM output advances the checkpoint | Unparseable output was recorded as a "rejection" and the run then saved its high-water mark | Unparseable or schema-less replies raise `LLMError`; the checkpoint advances only after proposals are stored, and any failure releases it untouched (`pipeline/consolidate.py:Extract`, `engine.py:consolidate`) |
| 4 | Concurrent consolidation creates duplicate proposals | Nothing prevented two runs from reading the same events; dedupe was a non-atomic read | Per-(actor, session) lease claimed through the atomic `Directory.update` (asyncio lock / Redis WATCH / Spanner transaction); the second concurrent run gets `Conflict` (`domain/checkpoint.py`) |
| 5 | Equal timestamps cause skipped or repeated observations | The checkpoint kept only the last batch's boundary ids, with a 1 ms window; adapters did not order ties; the Redis reader stopped early in stream (append) order | `(ts, id)` cursor plus the ids processed in a 5 s window; every adapter orders by `(ts, id)`; the Redis reader scans to the end from `since − 60 s`; the contract kit checks tie order and out-of-order appends |

Known limitations investigated:
- **Partial batch failure: fixed.** Committed slots are now indexed, invalidated and audited before the
  error is raised (`test_a_failed_slot_does_not_strand_the_committed_ones`). A failed audit append no
  longer fails a committed write.
- **Cache invalidation failure: mitigated.**
  - The bump is retried, and failures are logged and counted in health.
  - Because hits are re-validated, a lost invalidation can no longer show deleted, superseded or
    expired memories (`test_cached_recall_never_serves_a_deleted_memory_when_invalidation_fails`).
  - What remains: a memory written meanwhile can be missing from cached recalls for up to 60 s.

Design decisions:
- Checkpoints live in the existing `Directory` port: no new table, queue or lock service, and every
  backend already has an atomic `update`. The port docstring now says it holds coordination facts.
- A concurrent run is refused (409), not queued or merged: simple and visible, and the caller retries.
- Validating cache hits costs one point read per hit. Correctness of deletion beats the saved round trip.
- Checkpoints are not migrated from the old `consolidation` events (zero users). A session consolidated
  under the old scheme would be read from the start once; dedupe drops identical proposals.

Verification (25 Dec 2026):

| Check | Result |
|---|---|
| Supplied review tests (`test_everstate_review.py`) on `41b4df0` | 5 failed (as reported) |
| Supplied review tests after the fixes | 5 passed |
| Full suite, in-process + Redis 8.2 + Spanner emulator | **210 passed, 5 skipped** (Ollama ×2, live Qdrant, live Pinecone, and the replica test's in-process variant) |
| Full suite, in-process only | 143 passed, 72 skipped |
| Core-only install (no Google SDK, ADK or MCP) | 133 passed, 76 skipped |
| New edge-case tests against the unfixed engine (`41b4df0`) | 20 failed, 7 passed |
| Dashboard `npm ci` + `tsc` + `vite build`; landing build | pass |
| Remaining warnings | 6, all the pre-existing Starlette `TestClient` per-request-cookie deprecation in `test_firebase.py` |
| Re-verification from a clean run (same day, after `aafa861`) | identical results: full suite 210 passed / 5 skipped; Redis-backed tests 61 passed / 1 skipped; Spanner emulator 6 passed; in-process 143 / 72; core-only 133 / 76; dashboard and landing builds pass; supplied review file SHA-256 `b56be111…54fd5dc`, identical to the reviewer's copy |

## Phase 7 review fixes (independent review of `4354344`)

The reviewer supplied `tests/everstate/test_everstate_phase7_review.py` (unmodified): 10 cases across the
in-process and Redis backends. All 10 failed on `4354344` and pass now. `tests/everstate/test_phase7_followups.py`
adds 20 edge cases, of which 18 fail on `4354344`; the 2 that pass guard that valid cache hits are still served.
A Spanner emulator test covers the same fixes on Spanner.

| # | Finding | Root cause | Fix |
|---|---|---|---|
| 1 | Cached recall explanations keep deleted suppressed memories when invalidation fails | Cache-hit validation checked only the returned memories, not the suppressed ones in the explanation | Suppressed memories are validated the same way (`engine.py:_cache_still_valid`) |
| 2 | Receipts claim recall-cache invalidation that failed; embedding-cache deletion failures are silent | `forget` ignored `bump_generation`'s result and hard-coded `recall_cache: 1`; `SafeCache.delete` turns errors into "0 removed" | `DeletionReceipt.incomplete`; `recall_cache` is 0 on failure; `SafeCache.delete_reliably` returns None when the cache is unreachable; shown in the audit event, the API and the dashboard |
| 3, 4 | Recreating a deleted team or agent with the same id reattaches its memories | Memories are keyed by `team:<id>` / `agent:<id>`; deletion removed only the directory record | Deletion retires the id: a tombstone that grants nothing, reuse refused (409), memories kept for tenant admins; all transitions through one atomic `Directory.update` (`domain/directory.py`) |
| 5 | Pending counts show 0 after a partial consolidation | Counted observations newer than the last run's audit event, not what the checkpoint still holds | `sessions()` counts with `Checkpoint.select`, the rule the next run uses |

Also: `baseUrl` was removed from `web/tsconfig.app.json`. The `@/*` path still type-checks; Vite never had an alias for it,
and no source uses it.

Design decision (teams and agents): I considered three options.
- **Cascade-delete the memories:** rejected. Deleting a directory record must not silently destroy data.
- **Per-incarnation scope ids:** rejected. It changes scope keys everywhere, which is a redesign.
- **Permanent tombstones:** chosen. They are race-free on every backend, because the decision lives in one document's
  atomic update, even for a write that was authorised just before the deletion.

The cost is that ids cannot be reused.

Verification (25 Dec 2026):

| Check | Before (`4354344`) | After |
|---|---|---|
| Phase 7 review file (in-process + Redis) | 10 failed | 10 passed |
| New edge cases (`test_phase7_followups.py`) | 18 failed, 2 passed | 20 passed |
| Full suite (in-process + Redis 8.2 + Spanner emulator) | 219 passed, 5 skipped (before the new files) | 250 passed, 5 skipped |
| Redis-backed tests (`-k redis`) | 63 passed, 1 skipped | 78 passed, 1 skipped |
| Spanner emulator tests | 6 passed | 7 passed |
| In-process only | 150 passed, 74 skipped | 165 passed, 90 skipped |
| Core-only install | 140 passed, 78 skipped | 155 passed, 94 skipped |
| First review file (`test_everstate_review.py`) | byte-identical, 5 passed | byte-identical, 5 passed |

The 5 skips in the full run need Ollama, Qdrant or Pinecone, or several separate engine processes.
The dashboard type check and build pass, and so does the landing build. Over HTTP I checked chat, a partial-batch
pending count, promote, recall, a forget receipt and the team lifecycle (409 on reuse, 403 for a former member, data
still visible to a tenant admin). A headless walkthrough of all 11 dashboard views ran with no errors except the
expected 401 before sign-in.

Remaining limitations from this round:
- **Retired ids are permanent and their tombstones are never cleaned up.** Reusing a name means choosing a new id.
  An operator who deletes a tombstone by hand re-enables reuse, and with it reattachment if the memories remain.
- **A write authorised just before a concurrent team deletion can still land in the retired scope.** It is not
  exposed: only tenant admins can see it, and the id cannot be reused.
- **A failed embedding-cache removal is reported, not retried.** The vectors expire with their 7-day TTL.
  A failed recall-cache bump is also not retried. Cache-hit re-validation keeps deleted content out of recall either way.
- **The `sessions()` pending count reads one checkpoint document per listed session** (at most `limit`, default 100).
  It also reads only the newest 20,000 events, so for larger histories the counts are lower bounds.


## Manual-testing fixes (Redis + Ollama EmbeddingGemma, 26 Dec 2026)

Five issues were found by hand with the `redis` profile, Ollama EmbeddingGemma and the offline LLM.

| # | Issue | Root cause | Fix |
|---|---|---|---|
| 1 | Unrelated questions return memories (blood group → pet) | One global cosine floor (`min_similarity = 0.1`) for every embedding model. For EmbeddingGemma it sat below the best match of every unanswerable question; the blood-group question scores 0.164 against the pet memory | Floor calibrated per model family (`config.CALIBRATED_MIN_SIMILARITY`): EmbeddingGemma 0.32, chosen as the Youden-optimal threshold on 48 answerable and 56 unanswerable questions; uncalibrated models keep 0.1; `EVERSTATE_RECALL_MIN_SIMILARITY` overrides; the System page shows the floor and its source |
| 2 | Cache hits show historical timings and leave validation out of the total | `_from_cache` computed `latency_ms` before `_cache_still_valid` ran, and returned the stored trace of the computation that filled the entry | A hit reports `cache_lookup` + `cache_validate` and a total measured after validation. A computed recall also reports `cache_lookup` and `cache_store`. The dashboard shows "re-validated N memories" for a hit |
| 3 | 720–3150 ms embedding latency | Measured below: query embedding is 99.6% of a computed recall. EmbeddingGemma ships as BF16, and Ollama's CPU backend in Docker on Apple silicon (`armv8.2`, no BF16 kernels) runs it at 0.7–1.9 s per query; after 5 idle minutes Ollama unloads the model and the next request pays ~1.8 s to reload it. Profiling also exposed a fixed 30 s timeout per chunk of up to 64 texts, which every bulk write above ~30 texts exceeded (32 texts took 30.0 s), so chunks were cancelled and retried while Ollama kept computing | Chunk timeouts grow with chunk size (`vectors.embed_timeout`: configured budget + 2 s per extra text), in both `ResilientEmbedder` and the Ollama HTTP call. `OLLAMA_KEEP_ALIVE=1h` in the compose simulator. Measured the Q8 QAT model as an opt-in (below); default unchanged |
| 4 | Import UX: no feedback, repeatable submissions, misleading partial results | The whole file went in one request with no busy state. A schema error in one item rejected the file (422), and an infrastructure error mid-way returned 5xx after earlier items were written. Retrying re-queued every proposal, and a retried transcript import duplicated its turns | `MemoryService.import_memories`: items are validated one by one; identical ACTIVE memories or pending proposals count as `unchanged`; an infrastructure error stops the request and is returned in `stopped`. The dashboard sends 25 per request with progress, the button is disabled and the dialog can't close mid-import, failed items stay in the editor. Transcript turns carry the import's content hash and position, so a retry skips stored turns |
| 5 | System page warns "data is lost on restart" with Redis + offline LLM | `EPHEMERAL` mixed in-memory storage with stand-in models, and one banner described them all as data loss | `NON_DURABLE`, `PROCESS_LOCAL` and `STAND_IN` are reported separately (`describe().non_durable` / `stand_ins`). The Redis store's health probe reports server persistence (AOF / RDB `save`). The page warns about data loss only for in-memory storage or Redis with persistence off, and notes the offline LLM separately. The Cloud Run refusal is unchanged |

**Relevance benchmark** (`python -m benchmarks.run --suites relevance`, results in `benchmarks/results/2026-12-26T140327Z.json`).
EmbeddingGemma BF16, measured through the engine; identical on in-process and Redis 8.2 (Q8 vector sets):

| Set | Floor | Answer returned | Answer @1 | Unrelated memories per answerable question | Unanswerable questions left empty | Memories per unanswerable question |
|---|---|---:|---:|---:|---:|---:|
| 8 profile memories, first-person questions (8 / 16) | 0.1 (before) | 100% | 100% | 6.25 | 0% | 7.19 |
| | **0.32 (after)** | **100%** | **100%** | **0.25** | **81%** | **0.31** |
| 40 paraphrase targets among 200 distractors (40 / 40) | 0.1 (before) | 90% | 68% | 7.1 | 0% | 7.7 |
| | **0.32 (after)** | **78%** | **68%** | **1.62** | **80%** | **0.42** |

Pooled over both sets (raw similarities, 48 answerable / 56 unanswerable): floor 0.1 keeps 100% of answers and empties 2%;
0.32 keeps 83% and empties 82% (Youden's J 0.655, the maximum; 0.33 ties, so the lower floor was taken). A floor fitted
on the 40 targets alone generalises to the held-out profile set: 8/8 answers kept, 13/16 unanswerable questions left empty.

Alternatives measured and rejected:
- **A query-adaptive margin over an empty-document baseline:** AUC 0.79–0.88 against 0.84–0.87 for raw cosine. It is not
  consistently better, and it adds complexity.
- **A z-score against the other candidates:** AUC 0.66–0.73.
- **A cut relative to the top hit:** it removes some noise but costs answers. The gap between the first and second hit is
  often under 0.01.

**Embedding profile** (through `CachedEmbedder → ResilientEmbedder → Ollama`, redis profile):

| Request | BF16 `embeddinggemma` (default) | Q8 `embeddinggemma:300m-qat-q8_0` |
|---|---:|---:|
| Cold (model unloaded) | 2.4 s (quiet machine), 6.8–7.6 s (loaded machine) | 2.0 s |
| Warm, new query, p50 | 0.8 s (quiet), 1.4–1.8 s (loaded) | 0.20–0.28 s |
| Cached query embedding (Redis) | 0.5–0.6 ms | 0.6 ms |
| Recall cache hit, end to end (incl. validation) | 1.5–1.7 ms | 1.7 ms |
| Everything in a computed recall except the embedding | < 7 ms | < 7 ms |

Measured in the same session, interleaved on the same requests, Q8 is 6.5× faster warm (p50 284 ms vs 1,847 ms) with
the same recall@1 (28/40 among 240) and AUC 0.882 vs 0.871. Its own Youden floor is 0.34, and the family floor 0.32 is
within 0.035 J of it.

Batching does not help on this backend: 8 texts in one request took 7.4 s against 5.7 s as 8 single requests.
So the import keeps one embedding call per memory.

The default model is **not** changed: recall serves only memories embedded with the active model id, there is no
re-embedding tool yet, and switching would hide every stored memory. Running Ollama natively (Metal GPU) instead of in
Docker should be much faster still; it was not measured here.

Verification:

| Check | Before (`1859ad0`) | After |
|---|---|---|
| Full suite (in-process + Redis 8.2 + Spanner emulator + Ollama) | 252 passed, 3 skipped | **281 passed, 3 skipped** (Qdrant, Pinecone, multi-process) |
| Redis-backed tests (`-k redis`, incl. Ollama) | — | 95 passed |
| In-process only / core-only install | — | 185 passed, 99 skipped / 175 passed, 103 skipped |
| Independent review files | unchanged | unchanged (byte-identical; SHA-256 verified), passing |
| New regression tests (`test_manual_review.py`, 26) | 24 failed, 2 passed (the two that pass are guards) | 26 passed |
| Semantic tests (Ollama, in-process + Redis) | 2 passed | 4 passed (the ranking test now sets the floor to 0 explicitly; a new test checks the floor on the profile set) |
| Spanner emulator | 7 passed | 8 passed |
| Dashboard type-check + build, landing build | pass | pass |

In the dashboard, with the reported configuration (redis + Ollama + offline LLM), I checked in headless Chrome:
- **System page:** no data-loss banner. A persistence warning appears only because the test Redis runs without
  AOF/RDB, plus a separate offline-LLM note.
- **Import of 32 items:** progress shown, button disabled. 30 imported; the 2 invalid items stay in the editor with
  their errors.
- **Same import retried:** "30 already present", and the store still holds 30 memories.
- **Recall:** computed, then a cache hit whose trace lists only `cache_lookup` and `cache_validate`.

## Release-readiness pass (26 Dec 2026)

### 1. Correctness: independently reproduced issues

A regression test came first for each issue (`tests/everstate/test_release_review.py`: on `6696b3f`, 32 failed and 11 passed,
the passing ones being guards such as rejecting kind lists; with the fixes, 43 passed and 3 skipped, the in-process
variants of cross-instance cases).

| Issue | Root cause | Fix |
|---|---|---|
| Concurrent imports create duplicate proposals | "Already pending?" was a read before the write, so concurrent requests all saw nothing and all wrote | Imported proposals get an id derived from `(tenant, scope, kind, key, content)`. `plan_versioned_write` gains a create-once rule: a new write whose id is stored is a no-op returning the stored row. Every store already reads that row inside its transaction, so this is atomic on every backend and across instances. A reviewed proposal is not re-queued |
| Concurrent transcript imports duplicate messages | Skipping turns stored by an earlier attempt was also read-then-append | A short lease on `(session, import id)` via the atomic `Directory.update`. A concurrent import gets 409 and can be retried. Deleting a session still allows importing it again |
| Retrying a file with several values for one key adds versions | Items were written in file order, so a retry re-wrote the first value (a new version) and then the last (another) | The last value per `(scope, key)` wins within a request (`replaced_in_file`), and the dashboard never splits items that could share a slot across its 25-item requests (corrected in 7d) |
| Objects, arrays, booleans accepted as key or content | `str()` coerced every field | `ImportItem.parse` requires strings for key, content, scope, scope id and kind, and a real number (not a boolean, string or NaN) for confidence |
| Cached recalls bypass a raised similarity floor | The recall-cache key covered the query's own floor, not the configured one | The key fingerprints the effective floor, scoring weights and candidate pool, so a changed floor, or another instance configured differently on the same cache, misses |

Verified on in-process, Redis (including two engine instances) and the Spanner emulator (two instances), and over
HTTP against a running service:
- 4 parallel imports of one proposal queue it once;
- a file with two values for a key stores only the last;
- of 3 parallel transcript imports, 1 succeeded and 2 got 409, and the retry left exactly 3 turns.

### 2. Retrieval quality: a relevance study, and why the floor stays at 0.32

The question: the 0.32 EmbeddingGemma floor rejects unrelated questions but loses indirect matches (a dinner question
against a vegetarian preference at cosine 0.20). The datasets are new:
- **Calibration:** the 40 paraphrase targets among 200 distractors, plus 6 multi-memory questions, against 40
  unanswerable ones; and the 8-memory profile with 8 direct and 7 indirect questions, against 16 unanswerable ones.
- **Held-out:** another person and workplace, with 24 memories, 8 direct, 12 indirect and 6 multi-memory questions,
  and 22 unanswerable ones, alone and among the distractors. It was written separately and never used to choose.

Every answer above is now part of `python -m benchmarks.run --suites relevance`.

Methods compared, on cached EmbeddingGemma vectors, under the current prompts, the memory key as the embedding title,
and a question-answering query prompt:
- a global floor;
- a separate floor for the best match;
- a cut relative to the best match (also a guardrail-safe variant applied after arbitration);
- kind-specific floors.

The selection objective, declared before the results, was context F1 on calibration only, where a missed and an
irrelevant memory count the same.

Findings:
- **The F1-optimal rules return about one memory per question.** A cut 0.02 below the best match raised F1
  0.42 → 0.63 on calibration and 0.51 → 0.59 on held-out, but lost multi-memory answers. The guardrail-safe variant
  lost a direct answer on held-out (recall 0.56 → 0.47). Both make the reported problem worse.
- **Restricting to rules that lose nothing on either calibration set** picks kind-specific floors (0.35 for facts,
  0.33 for others). On held-out they cut irrelevant context (0.67 → 0.44 per question) but lose an indirect answer
  (indirect recall 0.50 → 0.42). The held-out numbers of these top candidates were printed while comparing them,
  so the held-out set is no longer a clean selection signal for them. That is a reason not to pick among them by
  their held-out scores.
- **Indirect answers cannot be separated by similarity.** They score about 0.2, and 72–81% of unanswerable
  questions have a best match at or above the reported example's 0.202. In both corpora the chicken question's best
  match is an unrelated memory (0.204, 0.202), ahead of the diet memory.
- **Prompt variants did not help:** neither the key as title nor the question-answering prompt beat the current
  prompts on calibration.
- **The floor is still optimal:** the Youden-optimal floor on the larger calibration set is 0.34, against 0.32
  (J 0.568 vs 0.565, a tie).

**Decision: no change to retrieval behaviour.** The simplest evidence-backed option is to keep the calibrated floor:
everything else either loses valid matches out of sample or is indistinguishable from it. The real fix for indirect
questions is a reasoning step (an LLM or cross-encoder reranker over borderline matches). That is a new capability,
so it is on the roadmap rather than in this pass.

Measured through the engine (`benchmarks/results/2026-12-26T154330Z.json`, identical in-process and on Redis):

| Set | Floor | F1 | Relevant memories found (direct / indirect / multi) | Unrelated per answerable | Unanswerable empty |
|---|---|---:|---:|---:|---:|
| held-out, 24 memories | 0.1 | 0.16 | 94% (100 / 100 / 83) | 6.85 | 4% |
| | **0.32** | **0.63** | 56% (100 / 50 / 33) | **0.15** | **86%** |
| held-out among 200 distractors | 0.1 | 0.12 | 75% | n/a | 4% |
| | **0.32** | **0.42** | 56% | 1.19 | **82%** |
| calibration: targets among distractors | 0.32 | 0.39 | 77% (indirect 78, multi 75) | 2.11 | 80% |
| calibration: profile | 0.32 | 0.62 | 67% (direct 100, indirect 29) | 0.13 | 81% |

The floor rules are post-filters, so they add no latency. A new question costs the query embedding, p50 1.9–2.1 s
with BF16 EmbeddingGemma on CPU under load; retrieval is 4 ms on Redis, and a cached recall 1.5 ms.

### 3. Landing site

The live site (everstate.vercel.app) had a hero integration diagram, Get started, Frameworks and Roadmap sections
and "Clone & run" calls to action. None of these was in the repository, in any branch, the local `everstate-main`
copy or the zip archives.

They were recovered from the deployed bundle: Babel turned the compiled `jsx()` calls back into JSX, and the CSS
rules were extracted. They were merged into `landing/src/App.tsx` and `landing.css`, keeping the newer local art and
copy and the live design and animations.

Every claim was corrected against the code:
- `pip install everstate` (not on PyPI) → `git clone`;
- the placeholder GitHub link → the real repository;
- "1.3 ms recall", "0.70 Recall@1 (pre-unification)", "15+ adapters behind 7 interfaces" and "8 ports, each with
  a contract kit" → measured or counted figures (contract tests cover the 5 storage ports);
- the BigQuery and Firestore chips → the current adapters;
- the "6 agent tools" MCP config with `src.mcp_server` and `EVERSTATE_OFFLINE` → `python -m everstate.mcp` with
  `EVERSTATE_URL` and `EVERSTATE_API_KEY` (5 tools);
- the Cloud Run card's "agent services" → one service;
- `cp .env.example .env` (never loaded) → removed;
- Node 20+ → 20.19+;
- the completed or removed roadmap items (legacy routes, DreamLab, a web-research port that already exists) →
  the open items from this file;
- the hero animation's "email / doc / calendar" fragments → what Everstate ingests.

The framework examples now use the governed integrations: `MemoryService`, and `everstate.integrations.adk`, whose
agent writes are proposals. Each was run against this code:

| Example | Result |
|---|---|
| Plain Python | Run offline; it printed the governed guardrail |
| Google ADK | `build_agent` built an `LlmAgent` with `recall_memory` and `save_memory` |
| LangGraph | `langchain.agents.create_agent` (LangChain 1.7.1, LangGraph 1.3.6; `create_react_agent` is deprecated) was run end to end with a scripted model that called `recall_memory`; `save_memory` returned a proposal |
| MCP | The exact client config, launched over stdio with the `mcp` client: tools `recall, remember, observe, end_session, list_proposals`; `remember` returned `requires_review: true` |
| REST | The curl commands against a running service |

### 4. Repository consistency

- **README:** a clone step and Node 20.19+; the import and export routes; the benchmarks and status sections
  rewritten from the 26 Dec run (semantic recall is no longer "not re-measured").
- **Architecture:** the create-once write rule, idempotent concurrent imports, cache-key fingerprinting, and the
  relevance study.
- **Code:** install hints no longer say `pip install everstate[...]`; "Dream cycle" and Firestore mentions were
  removed from code comments.
- **Landing art:** InfraScene now says 8 ports.
- **Benchmarks:** the console summary keys fixed; throughput below 10/s is printed with one decimal (it showed 0).
- **Dependencies:** every declared Python and npm dependency is imported (the npm "unused" ones are TypeScript and
  its type packages).

### 5. Verification

| Check | Result |
|---|---|
| Full suite: in-process + Redis 8.2 + Spanner emulator + Ollama semantic | **325 passed, 6 skipped** (in-process variants of cross-instance tests ×4, Qdrant, Pinecone) |
| Redis-backed tests / Spanner emulator | 118 passed / 9 passed |
| In-process only / core-only install | 203 passed, 124 skipped / 193 passed, 128 skipped |
| Independent review files | byte-identical to the supplied copies, passing |
| Fresh copy of the working tree: `make install`, `make build`, `make test`, serve | pass; 205 passed, 126 skipped; `/api/health` ok, `/` redirects to `/login` |
| Dashboard and landing type-check and production builds | pass |
| Dashboard journeys (redis + Ollama + offline LLM, headless Chrome): every page; 32-item import with progress and partial result; System page; recall computed then cached | pass; only the expected 401 before sign-in |
| Landing in headless Chrome, desktop and 390 px | no console errors, no horizontal overflow |

## Pre-merge cleanup (27 Dec 2026)

**Dashboard import kept only the last entry per key before validating it.** `lastPerSlot` dropped every earlier
entry for a key, valid or not, and sent only the last. When the last one was invalid (content an object, an unknown
kind), the valid earlier value was never sent: reproduced with the dashboard's own code on a two-item file (Zed,
then an object), where the old dashboard stored nothing and a single API request stored "I use Zed.". The server
was already right, because it validates every item before applying "last valid value wins".

Fix: the dashboard no longer decides anything. `web/src/lib/importBatches.ts` splits a file into 25-item requests
without ever separating items that could share a slot. Its grouping is coarser than the server's (it ignores the
scope and all whitespace in the key, covering `str.strip()` and team-id normalisation), so items the server treats
as one slot always reach it in one request. The server then validates, deduplicates and counts `replaced_in_file`,
and the dashboard sums the counts. Batched and single-request imports therefore give the same result, on the first
import and on a retry. A client that splits a file differently gets per-request behaviour, which the
`import_memories` docstring now states.

Regression tests (the bug was in the dashboard, so the service test guards behaviour that was already right; the
other two cover the new batching, which did not exist before):
- `test_an_invalid_later_entry_does_not_discard_an_earlier_valid_one` (service, in-process and Redis);
- `test_dashboard_batches_give_the_same_result_as_one_request` runs the dashboard's batching in Node on a 47-item
  file (repeated keys across batches, invalid later entries, team ids `Eng` / ` eng`, a non-object) and checks that
  totals and stored versions equal a single request, twice. It skips without Node 22.18+;
- `web/tests/importBatches.test.ts` (`npm test`, Node's built-in runner, no new dependency): slots are never split,
  every item is sent once in file order, an oversized slot is sent alone.

Headless Chrome on the built dashboard: a 34-item file with a valid `editor` first, an invalid `editor` and a
second `pet` value later imported 32 active, 1 replaced and 1 failed, kept "I use Zed." and the later pet value at
version 1, and three retries wrote nothing.

Documentation: Phase 7c is committed (`6700124`); the calibration set has 56 unanswerable questions (the landing said
48) and 117 questions in all (this file said 104); embedding latency, contended Redis write throughput and the
relevance limitation now quote the latest run; the 25 Dec result file is named as the source of the scaling figures.

| Check | Result |
|---|---|
| Full suite: in-process + Redis 8.2 + Spanner emulator + Ollama semantic | **329 passed, 6 skipped** (same 6 as before) |
| Redis-backed tests / Spanner emulator | 120 passed / 9 passed |
| Without Redis or the emulator | 207 passed, 128 skipped |
| `npm test`, `npm run typecheck`, `npm run build` (dashboard); landing `tsc` + build | pass |
| Fresh copy of the tree: `make install`, `make build`, `make test`, `npm test`, serve | pass; 207 passed, 128 skipped; `/api/health` ok, `/` redirects to `/login` |
| Independent review files | byte-identical to the supplied copies, passing |

## Known limitations and remaining work

- **Contended writes on Redis.** `WATCH` retries reach about 100 writes/s for 40 concurrent writers of one
  key on 4 replicas (76–124 in the 26 Dec runs, 30–60 on 25 Dec); correctness holds. After 50 lost races the write raises `Conflict` (HTTP 409) and the client should retry.
- **Concurrent consolidation is refused, not queued.** The second run gets 409. A run that crashes holds the
  session for up to `timeout × (retries + 1) + 60 s` (about 4 minutes with the defaults) before its lease expires.
- **Late events beyond the skew window.** An observation whose timestamp is more than 5 s older than the session's
  cursor when it is written is never consolidated (a timestamp cursor cannot see it). Normal appends use the
  current time, so this requires clock skew above 5 s or a backdated import into an already consolidated session.
- **A lease that expires mid-run** (a model call slower than the lease) lets a second run start. The first run's
  checkpoint commit then fails with `Conflict`, but its proposals are already stored, so near-duplicate proposals
  are possible with a non-deterministic model. Exact duplicates are still dropped by dedupe.
- **Partial consolidation failure across sessions.** In a multi-session run, if committing one session's checkpoint
  fails after another committed, the failed session's events are reprocessed later; dedupe drops identical proposals.
- **Cached recalls can omit new memories for up to 60 s** if invalidation fails while Redis is unhealthy
  (they can no longer show removed ones).
- **Deleted content's cached embedding vectors** stay until their TTL (7 days) if the cache is unreachable during
  `forget`. The receipt now reports this in `incomplete` (see "Phase 7 review fixes"), but nothing retries later.
- **Redis event log reads** scan the tenant's stream from `since − 60 s` to the end: fine at the `redis` profile's
  scale, not for very large tenants.
- **Consolidation is synchronous** in the request. Move it to a queue if p95 end-session exceeds about 15 s.
- **Deleting a team or agent** retires its id permanently and keeps its memories for tenant admins to review or delete.
  A retired id can never be reused, even after its memories are deleted. Recreating it raises 409; choose a new id.
- **The relevance floor drops indirect answers.** At 0.32, on the held-out set EmbeddingGemma finds every direct
  answer but only half of the memories needed for indirect questions (a dinner question against "is vegetarian"
  scores about 0.2) and a third of those for multi-memory questions; 14–18% of unanswerable questions still return a
  memory (latest run, `benchmarks/results/latest.md`). A bi-encoder alone cannot separate these. Callers can raise the floor per query;
  lowering it needs `EVERSTATE_RECALL_MIN_SIMILARITY`.
- **Only EmbeddingGemma is calibrated.** Vertex `gemini-embedding-001` and OpenAI-compatible embedders keep the
  permissive 0.1 until calibrated with `benchmarks.run --suites relevance` (that needs their credentials; not done
  here). The calibration set is 117 hand-written questions (61 answerable, 56 unanswerable; 48 more are held out), so treat the floor as a measured default, not a guarantee.
- **No re-embedding tool** (audit EMB-MODEL). Switching to the faster Q8 EmbeddingGemma, or to any other model, hides
  existing memories until they are re-embedded.
- **Embedding on CPU in Docker is slow** (0.7–2.1 s per query across runs, BF16; 1.9–2.1 s in the latest). Interactive recall pays this once per new query;
  the import pays it once per memory, about 1 s each.
- **Imports are create-once per proposal.** A proposal that was reviewed is never re-queued by importing the same
  content again; to re-propose it, change its wording. A concurrent import of the same transcript gets 409 and must
  be retried (the dashboard says so).
- **The landing page is rebuilt from the deployed bundle.** Its Get started, Frameworks and Roadmap sections and the
  hero diagram were never committed; they were recovered from everstate.vercel.app's JavaScript and CSS.
- **Redis persistence is reported, not enforced.** `durable` is `null` where `CONFIG` is blocked (Memorystore).
- **The dashboard has no automated UI tests.** Only its import batching has unit tests; the rest was verified by
  type-check, build and a scripted headless walkthrough.
- **Local developer login sessions** live in process memory and are lost on restart (development only).
