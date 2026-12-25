# Everstate: Phased Migration Plan

> Turns `TECHNICAL_AUDIT.md` findings (IDs such as `V2-01`) into ordered, reversible changes toward
> `TARGET_ARCHITECTURE.md` (decisions such as `ADR-4`). No code has been changed in Phase 1.
>
> **Priorities.** **P0**: security or data-loss exposure; do first. **P1**: correctness and
> consolidation; needed before calling it production-ready. **P2**: cleanup, scale and polish.

---

## Overview

```mermaid
flowchart LR
  P0[Phase 0<br/>Stop the bleeding<br/>P0] --> P1[Phase 1<br/>Engine correctness<br/>P0]
  P0 --> P2[Phase 2<br/>Production foundation<br/>infra + tenancy<br/>P0/P1]
  P1 --> P2
  P2 --> P3[Phase 3<br/>Backfill + move legacy<br/>routes onto engine<br/>P1]
  P1 --> P4[Phase 4<br/>Deletion, retention, audit<br/>P1]
  P2 --> P4
  P3 --> P5[Phase 5<br/>Decommission + hardening<br/>P2]
  P4 --> P5
```

| Phase | Priority | Main findings closed | Schema change | Rough size |
|---|---|---|---|---|
| 0 Stop the bleeding | P0 | OPS-01 (contain), OPS-02, LEG-01, V2-01, V2-02, ENG-09, LEG-04, ASYNC-01, MEM-LEAK, DOC-* | None | 1 week |
| 1 Engine correctness | P0 | ENG-01, 04, 05, 06, 07, 08, 10, 16, 18, 19, PERF-01, TEST-02, TEST-03 | None (Redis Lua only) | 1–2 weeks |
| 2 Production foundation | P0/P1 | OPS-01 (fix), OPS-04, OPS-05, ENG-13, V2-03, V2-04, ADR-3/5/6/7/12 | New Spanner tables + Memorystore | 2 weeks |
| 3 Backfill + route migration | P1 | LEG-02, 03, 06, 07, LEG-ISO, LEG-RACE, LEG-FALLBACK, AGENT-SESS | Data backfill into new tables | 3–4 weeks |
| 4 Deletion and retention | P1 | ENG-12, RET-01, ENG-EMB-STALE, ADR-9 | New tombstone table, TTL policies | 1 week |
| 5 Decommission and hardening | P2 | OPS-03, PKG-01, BENCH-*, STUDIO-SIM, remaining | Drop legacy tables (after window) | 2 weeks |

The estimates assume one engineer who knows the code and are only for ordering.

Rules for every phase:
- One finding or decision per pull request where possible.
- Each PR lands with its test.
- Feature flags guard behaviour changes visible to the console.
- No dual-write between legacy and engine stores. Cutover happens per route group, with an idempotent re-backfill before each flip.

---

## Phase 0: Stop the bleeding (P0)

**Goal:** close the security holes and the silent data loss without changing architecture or schema.

| # | Change | Files | Finding |
|---|---|---|---|
| 0.1 | **Contain ephemeral v2.** At startup, if `K_SERVICE` is set and the runtime uses `memory`, `hashing` or `offline` adapters, `/api/v2/*` returns `503 {"error":"engine not configured for production"}` unless `EVERSTATE_ALLOW_EPHEMERAL=true`. The full fix is in Phase 2. | `src/everstate/container.py` (new `is_ephemeral(settings)`), `src/ui_service/v2.py:30-35` | OPS-01 |
| 0.2 | **Bypass becomes opt-in.** Default `AUTH_DEV_BYPASS` to `false`. Set it explicitly in `docker-compose.yml`, `.env.example`, `Makefile:api` and the tests' `conftest.py`. | `src/common/firebase_session.py:89-93`, `src/common/auth.py:91`, `docker-compose.yml`, `.env.example`, `Makefile`, `tests/conftest.py` | OPS-02 |
| 0.3 | **v2 scope ownership.** Steps: (1) namespace the session scope server-side as `session:<email>/<id>`; (2) deny `team` and `agent` reads and writes unless the caller is an admin, as an interim measure until Phase 2 membership exists; (3) add SESSION to `_owned_or_admin`; (4) add an ownership check to `/feedback`. | `src/ui_service/v2.py:63-70,131-132,144-146,180-185,206-210` | V2-01, V2-02 |
| 0.4 | **Per-actor consolidation.** Pass `actor` into `ConsolidationState` and filter events by `e.actor == actor` as well as `session_id`. | `src/everstate/pipeline/consolidate.py:56-82`, `src/everstate/engine.py:201-206,283-287` | ENG-09 |
| 0.5 | **Legacy IDOR.** In every legacy route that takes `user_id`, derive it from `request.state.user_email` (through a mapping helper `legacy_user_id(email)`). Ship one release in **log-only mode** that logs mismatches, then enforce. Require admin for destructive Studio routes (`/api/studio/reset`, `/memories/delete`, `/memories/import`, `/categories/*` delete, `/backend/mutations/*/rollback`, `/scopes/promote`). | `src/ui_service/server.py:216-224,282,800-818,821,908,1141,1158,1339` and the Studio delete/import routes; new `src/ui_service/legacy_identity.py` | LEG-01 |
| 0.6 | **Agent and MCP identity.** Remove `user_id` from the ADK tool signatures and bind it from session state. The MCP server reads its user from `EVERSTATE_MCP_USER` and refuses to start without it. Remove `promote_scoped_memory`. | `src/preference_agent/agent.py:21-130`, `src/interview_agent/agent.py`, `src/mcp_server/server.py:56-277` | LEG-06, LEG-07 |
| 0.7 | **Dream Harvest gate.** Write only `certification["certified_records"]`, and fix the `certified` flag to mean "all passed". | `src/pipeline/bq_to_spanner_sync.py:171,532-544,627-640` | LEG-04 |
| 0.8 | **Unblock the event loop.** Wrap the synchronous calls in `run_in_threadpool`, or convert those handlers to `def`. | `src/ui_service/server.py:287,360,914,930,1020,5316` | ASYNC-01 |
| 0.9 | **Bound memory.** `deque(maxlen=10_000)` for telemetry logs; bounded LRU for `_v1_seen_event_ids`. | `src/common/telemetry.py:15`, `src/ui_service/server.py:5108` | MEM-LEAK |
| 0.10 | **Correct the claims.** Add the badge caveat (retrieval only, embedding excluded); state the test count as "132 offline / 148 with Redis"; say "laws run on local and Redis"; label AlphaEvolve and the RBAC panel as simulations; state that the console runs on the legacy API. | `README.md`, `docs/ARCHITECTURE.md`, `landing/src/App.tsx` | DOC-*, BENCH-02/03/04 |

**Dependencies.** None. These are independent PRs. 0.5 log-only must ship one release before enforcement.

**Database migration.** None.

**Backward compatibility.**
- 0.3 changes the session scope string in v2 responses. Prod v2 data is ephemeral (OPS-01), so there is nothing to migrate.
- 0.5 may break console flows that send `"demo-user-42"`-style ids. The log-only release measures this first.
- 0.6 changes MCP tool signatures, so the client configs need `EVERSTATE_MCP_USER`.

**Risks and rollback.**
- Each item is a small revertible PR.
- 0.5 is the riskiest, because the console may rely on the free-form user ids. Mitigate with log-only mode plus the mapping helper.
- 0.1 makes v2 unavailable in prod until Phase 2. That is intentional: unavailable is better than silently losing data.

**Acceptance criteria and tests.**
- New `tests/everstate/test_api_v2_authz.py`:
  - two users in one tenant and one user in another, impersonated by monkeypatching `get_authenticated_user_email`;
  - a table-driven matrix covering read, write, promote, delete and feedback across user, session, team, agent and org;
  - each expected outcome is asserted: 200, 403 or PROPOSED.
- A test where user B observes into user A's session id and A's `end_session` yields **no** proposals from B's text.
- `tests/test_ui_service.py`: user A cannot `GET /api/spanner/preferences/<B>`, and destructive Studio routes return 403 for non-admins.
- `tests/test_bq_summarization.py`: an ungrounded or low-confidence candidate is **not** written.
- A startup test with `K_SERVICE=x` and the local profile: `/api/v2/recall` returns 503.
- A unit test that a route's handler does not call blocking clients directly. A simple check is to assert that the sync calls are invoked through `run_in_threadpool`, using `pytest-mock`.

---

## Phase 1: Engine correctness (P0)

**Goal:** the engine is correct under concurrency and failure on every adapter we ship. No infrastructure is needed yet.

| # | Change | Files | Finding / ADR |
|---|---|---|---|
| 1.1 | Move the supersession logic from `Reconcile` into a pure `plan_versions(existing, incoming) -> VersionPlan`. Add `MemoryStore.write_versioned(...)`. Change `Reconcile` and `Persist` to call it. | `src/everstate/pipeline/remember.py:64-93`, `src/everstate/ports/__init__.py:104-121`, new `src/everstate/pipeline/versioning.py` | ENG-01, ADR-4 |
| 1.2 | Implement `write_versioned`:<br>- in-memory: lock held across read and write;<br>- Redis: Lua script over `es:k:{t}:<key>` plus the hashes;<br>- Spanner: `run_in_transaction`;<br>- Firestore: transaction, with the `limit*3` filter fixed. | `adapters/memory.py:20-67`, `adapters/redis/store.py` (+ `lua/write_versioned.lua`), `adapters/google/spanner.py:97-105`, `adapters/google/firestore.py:79-94` | ENG-01, ENG-15 |
| 1.3 | Atomic feedback: `MemoryStore.incr_feedback(tenant, ids, helpful)`. Redis uses `HINCRBY` fields; Spanner uses DML increment on new columns (Phase 2 DDL). Until then, the Spanner implementation does a transaction read-modify-write. | `engine.py:240-253`, the adapters, `pipeline/recall.py:48-51` (read counters) | ENG-04 |
| 1.4 | `promote`: if the plan says "duplicate of active X", mark the proposal `REJECTED(reason="duplicate_of:X")` and report it. Return results mapped by **id**, not by `(scope, key)`. | `engine.py:125-129,219-230` | ENG-05, ENG-06 |
| 1.5 | EventLog contract: results oldest-first, and `limit` keeps the **newest**. Add `session_id` and `actor` filters. Fix the Redis read to page backwards with `XREVRANGE`. | `ports/__init__.py:168-178`, `adapters/redis/__init__.py:50-69`, `adapters/memory.py:177-191`, `adapters/google/bigquery.py:62-87`, `pipeline/consolidate.py:76-82` | ENG-07, ENG-08 |
| 1.6 | Failure ordering: run `Invalidate` in a `try/finally` around emit. Make the recall event non-fatal (log plus counter). | `pipeline/remember.py:113-136` (or `Pipeline.run` finally-stages), `engine.py:163-169` | ENG-10, PERF-01 |
| 1.7 | Vertex timeouts and retries: pass `HttpOptions(timeout=…)` and apply bounded exponential backoff on 429/5xx. Embedder: check that the response length equals the input length. | `adapters/google/vertex.py:33-109`, `serving/__init__.py:44-49` | ENG-16 |
| 1.8 | `CachedEmbedder` uses `Cache.get_many` (MGET) and pipelined sets. | `serving/__init__.py:33-49`, `ports` Cache, `adapters/redis/__init__.py` | ENG-18 |
| 1.9 | Engine lifecycle: build it in the FastAPI `lifespan` (no lazy global, no race), and `aclose` it on shutdown. | `src/ui_service/v2.py:25-35`, `src/ui_service/server.py:66-74` | ENG-19 |
| 1.10 | Make scopes mandatory at the engine boundary: an empty list raises. | `engine.py:139-157`, `pipeline/recall.py:89` | ENG-RECALL-ALL |
| 1.11 | Remove the `gpt-6-luna` substitution. | `adapters/openai.py:80` | ENG-20 |
| 1.12 | CI: add a `redis:8` service so the laws and contracts run on Redis. Add `ruff` and `mypy src/everstate`. Pin actions by SHA. | `.github/workflows/ci.yml` | TEST-03 |

**Dependencies.** 1.1 before 1.2 and 1.4. 1.5 before 0.4's filter moves into the port (0.4 ships first as an in-pipeline filter).

**Database migration.** None in production. The Redis key layout is unchanged; the Lua script reads and writes the existing keys.

**Backward compatibility.**
- Adding Protocol methods breaks third-party adapters. Ship `everstate.compat.NonAtomicVersioning`, a mixin that gives the old non-atomic behaviour with a `DeprecationWarning`, and document it in `docs/ADAPTERS.md`.
- `EventLog.read` keeps its signature, with new optional keywords.

**Risks and rollback.**
- Lua script bugs: they are covered by the contract tests on a real Redis in CI.
- Spanner transaction aborts under contention are retried automatically by the client library. Monitor the abort count.
- Rollback means reverting the PR. There is no data shape change.

**Acceptance criteria and tests** (added to `everstate/testing.py` so that every adapter inherits them):
- **Concurrency law (new L11):** 50 concurrent `remember` calls on the same `(scope, key)` with distinct content leave exactly 1 ACTIVE row, and versions form a single chain from 1 to 50. Run it on memory and Redis in CI, and on Spanner in Phase 2.
- **Feedback law:** 100 concurrent helpful votes give a counter of exactly 100.
- **Events contract:** with 3,000 events, `read(limit=2000)` returns the newest 2,000, oldest-first. `session_id` and `actor` filters return only matching rows.
- **Promote duplicate:** the proposal ends REJECTED with the duplicate reason and leaves the queue.
- **Failure injection:** an EventLog that raises on append still bumps the generation, and the next recall is not served from cache.
- CI is green with Redis tests *executed* (expected ≥ 148 passed, 0 Redis skips).

---

## Phase 2: Production foundation (P0/P1)

**Goal:** a durable `gcp` profile on provisioned infrastructure, with real tenancy and authorization.

| # | Change | Files | Finding / ADR |
|---|---|---|---|
| 2.1 | **Spanner DDL**, appended to the existing append-only `ddl` list (`terraform/spanner.tf:204` documents the convention): `EverstateMemories` (with `Helpful`, `Unhelpful`, `LegacySource`), the `ByKey` and `ByScope` indexes, `EverstateEvents`, `ConsolidationRuns`, `Tenants`, `TenantDomains`, `Memberships`, `Teams`, `TeamMembers`, `Agents`. Generate the same DDL from code (`everstate.adapters.google.spanner.ddl`) and add a test that both match. | `terraform/spanner.tf`, `sql/everstate_spanner.sql`, `src/everstate/adapters/google/spanner.py:36-64` | OPS-04, ADR-3/6/7 |
| 2.2 | **Spanner exact KNN through `ByScope`.** Force the index and make `spanner_search` default to `exact` in the `gcp` profile. Set `serving=direct`. | `adapters/google/spanner.py:179-229`, `src/everstate/config.py:29-36,82` | ENG-13, ADR-3/5 |
| 2.3 | **Spanner EventLog adapter** (`events=spanner`), with session and actor key-prefix reads and `delete`. Register it in the registry. | new `src/everstate/adapters/google/spanner_events.py`, `registry.py:99-133` | ADR-6 |
| 2.4 | **Memorystore + networking:** a Redis instance, Direct VPC egress or a connector for the console service. | new `terraform/redis.tf`, `terraform/cloud_run.tf:224-360`, `terraform/variables.tf` | ADR-5 |
| 2.5 | **Terraform owns the env.** Remove `env` from `ignore_changes`. Set `EVERSTATE_PROFILE=gcp`, `EVERSTATE_REDIS_URL` and the Spanner names. `min_instances=1`. The deploy script sets only the image. | `terraform/cloud_run.tf:348-357`, `scripts/deploy_cloud_run_source.sh:85-93` | OPS-05, OPS-01 |
| 2.6 | **Tenancy and policy.** New `src/everstate/policy.py` (pure `authorize`) and `src/ui_service/tenancy.py` (resolve tenant and role from `Memberships`/`TenantDomains`, personal-tenant fallback, 60 s cache). v2 uses both; remove the `EVERSTATE_ADMINS` checks except for bootstrap. | `src/ui_service/v2.py` (most of it), new files | V2-03, V2-04, ADR-7 |
| 2.7 | **Admin API** for memberships and teams (`/api/v2/admin/*`), plus `scripts/bootstrap_tenant.py`. | new routes in `src/ui_service/v2.py` or `v2_admin.py` | ADR-7 |
| 2.8 | **Startup refusal** replaces the Phase 0 503 guard. Health reports the profile. | `src/everstate/container.py`, `src/ui_service/v2.py` | ADR-12 |
| 2.9 | **Consolidation idempotency** via `ConsolidationRuns`. | `engine.py:283-287`, `pipeline/consolidate.py` | IDEM-01, ADR-8 |

**Dependencies.** Phase 1 (transactions and the events contract) must be merged first. 2.1 comes before 2.2, 2.3 and 2.6. 2.4 comes before 2.5.

**Database migration.**
- DDL only. Spanner schema updates are online. The new indexes backfill in the background on empty tables, so they are instant.
- **No data migration is needed for v2**, because production v2 never persisted anything (OPS-01).
- Legacy tables are untouched.
- Edition: stay on the current edition; exact KNN needs no Enterprise. Record the decision.

**Backward compatibility.**
- The v2 request and response shapes are unchanged.
- Behaviour changes:
  - consumer-domain users get personal tenants;
  - team and agent access needs membership;
  - promotion needs a tenant admin role instead of the env list.
- Announce these in `CHANGELOG.md`.

**Risks and rollback.**
- **Cost.** Spanner storage for the `ByScope` index roughly doubles the vector storage. Memorystore has a fixed hourly cost. Get a sign-off with numbers before applying.
- **Networking misconfiguration** (Cloud Run to Memorystore). The engine treats Redis as a cache, so recall still works through Spanner when Redis is unreachable. Verify with a failure test.
- **Rollback:**
  - revert the env var to the previous revision with `gcloud run services update-traffic`, which keeps the Spanner data;
  - the DDL can stay, because unused tables are harmless;
  - dropping tables is a manual, reviewed step.

**Acceptance criteria and tests.**
- Deploy to staging. Write memories, force a new revision or scale to zero, and recall the same memories (OPS-01 closed).
- Laws L1–L11 pass against Spanner. Use the Spanner emulator in CI if it supports the vector functions in use (**verify**); otherwise run a nightly job against a dedicated test instance with `live_gcp` (`pyproject.toml:66`).
- The authorization matrix test is driven by `policy.authorize` and passes. The v2 HTTP authz tests from Phase 0 still pass with real memberships.
- Load test (locust or k6): 20 RPS recall at 1k memories per scope set. Record p50 and p95 including embedding, and the cache hit rate. Targets: p95 below 300 ms, error rate below 0.1%. These numbers are proposals; agree them before the test.
- `terraform plan` shows no drift after deploy.

---

## Phase 3: Backfill legacy data and move legacy features onto the engine (P1)

**Goal:** every user-facing feature runs on the engine, and legacy data lives in `EverstateMemories`.

### 3A: Backfill (idempotent, re-runnable)

New `scripts/migrate_legacy_to_engine.py`:

| Legacy source | Target | Mapping rule |
|---|---|---|
| `UserPreferences(UserId, PreferenceKey)` | `EverstateMemories`, scope `user:<email>` | `UserId → email` through `legacy_user_map.csv`. Unmapped rows go to tenant `legacy-quarantine` and are reported. `kind` comes from `Category` (`guardrail`/`procedural` → GUARDRAIL/PROCEDURE, else PREFERENCE). `content = CrystallizedBelief or "<key>: <value>"`. |
| `ScopedMemories` ORG / TEAM / AGENT | `org:<tenant>`, `team:<id>`, `agent:<id>` | Imported as **PROPOSED** with `metadata.legacy=true`. The legacy writes were ungated (LEG-04), so an admin must re-approve shared knowledge. |
| `ScopedMemories` USER | `user:<email>` | ACTIVE, with confidence capped at 0.8 and `metadata.legacy=true` |
| `UserSessionSummaries` | kind `EPISODE`, user scope | ACTIVE, with key `session_summary:<SessionId>` |
| BigQuery `agent_logs` (optional, last 30 days) | `EverstateEvents` observations | Only if you want legacy chats to be consolidatable. Default **off**. |

Rules:
- **Re-embed everything** with the production embedder. Legacy vectors are invalid (LEG-02).
- **Deterministic ids:** `MemoryId = "mem_" + uuid5(NS, f"{table}|{pk}")`. Reruns upsert, with no duplicates.
- `LegacySource = "<table>:<pk>"` for traceability.
- Modes: `--dry-run` (report only), `--apply`, `--since <ts>` (delta before each cutover).
- Output: a CSV report with counts per table (`read`, `migrated`, `quarantined`, `skipped:reason`) and a content checksum per row.

### 3B: Route groups move behind flags (strangler fig)

Each group gets `EVERSTATE_ROUTE_<GROUP> = legacy | shadow | engine`:
- `shadow` serves legacy, calls the engine in the background and logs differences. It is for read paths only.
- `engine` serves from the engine.

| Order | Group | Legacy files | New implementation | UI files |
|---|---|---|---|---|
| 1 | Preference reads (`/api/spanner/*`) | `server.py:800-818` | `engine.recall` / `store.find` on the caller's scopes | `web/src/lib/api.ts`, `web/src/studio/panels/MemoriesPanel.tsx` |
| 2 | Chat agents | `server.py:282-376,908-1040`, `interview_agent/*`, `preference_agent/*` | In-process ADK runner; tools per ADR-11; every turn → `observe` | `web/src/pages/ChatPage.tsx` |
| 3 | Harvest / consolidation | `server.py:460-560`, `pipeline/bq_to_spanner_sync.py` | `/api/v2/sessions/{id}/end` | `SessionsPanel.tsx`, `JobsPanel.tsx` |
| 4 | Review and governance (Studio tree, stage/commit, promote, consensus) | `server.py:1339-1412,2653-2795,3679-3966`, `spanner_client.py:1624-1763,2817-3156` | `/api/v2/proposals*`, `/api/v2/memories*`; consensus becomes a proposal-generating job | `MemoriesPanel.tsx`, `OpsPanels.tsx` |
| 5 | Coding-agent API `/api/v1/memory/*` | `server.py:5236-5745` | Compatibility shim over the engine (ADR-11 mapping), plus symbol metadata | none (external clients) |
| 6 | MCP | `mcp_server/server.py` | Thin `/api/v2` client | MCP client configs |
| 7 | Studio extras (eval, evolve, RBAC, PII, extractors, ingest services, categories, entities) | `server.py:1414-1685,2072-2504,3968-4670`, `studio/*` | Eval moves to the read-only `benchmarks/` view. RBAC and team admin move to the Phase 2 admin API. The rest is **removed**. | `OptimizePanel.tsx`, `OpsPanels.tsx` |

Per-group cutover procedure:
1. Run the backfill delta with `--since`.
2. Set `shadow` (read groups) for 3–7 days and review the diff log. Agree a target before cutover, for example ≥ 95% top-5 overlap on the golden queries, with every mismatch explained.
3. Run the backfill delta again.
4. Set `engine`.
5. Legacy writes for that group stop by construction, because the routes now call the engine.

**Dependencies.** Phase 2 (durable engine, tenancy). Group 2 depends on group 1, and group 3 on group 2. Groups 5 and 6 are independent once Phase 2 is done.

**Database migration.** Data copy into the new tables. Legacy tables are frozen (read-only) per group after cutover and dropped in Phase 5.

**Backward compatibility.**
- Response shapes of the legacy routes are preserved by mapper functions for one release (`src/ui_service/legacy_compat.py`). The web app is updated in the same release, and the shim is removed in Phase 5.
- External coding agents keep calling `/api/v1/memory/*` unchanged.

**Risks and rollback.**
- **Retrieval behaviour changes** (keyword or hash retrieval becomes semantic). Shadow mode quantifies the change before cutover.
- **Unmapped legacy user ids.** They go to quarantine, which is reported, never silently merged.
- **Rollback:** flip the group flag back to `legacy`. Writes made through the engine while the flag was `engine` do not exist in the legacy tables. Two options: (a) `scripts/export_engine_window_to_legacy.py` for the window, or (b) accept the loss of that window for non-critical groups. Choose per group *before* cutover, and write it in the PR.

**Acceptance criteria and tests.**
- Migration report: every legacy row is accounted for (`migrated + quarantined + skipped = read`). A rerun is a no-op (0 changes).
- A golden-set recall test on the migrated data with the production embedder. Record Recall@5 before and after.
- Console end-to-end tests (`tests/test_web_ui.py`, `tests/test_e2e_flow.py`) pass against engine-backed routes.
- `grep -rn "SpannerPreferenceClient" src/` shows only the shim and migration script once groups 1–6 are on `engine`.
- An agent tool test asserts that the agent cannot address another user. There is no identity parameter, and a prompt asking for "user B" returns only the caller's memories.

---

## Phase 4: Deletion, retention and audit (P1)

| # | Change | Files | Finding / ADR |
|---|---|---|---|
| 4.1 | `forget(..., cascade=True)`: expand the lineage, delete versions and source events in one transaction, write a `DeletionTombstones` row (no content), then bump the generation and delete the embedding-cache keys. The receipt adds the `versions`, `events` and `embedding_cache` planes. | `engine.py:289-300`, ports (`lineage`, `EventLog.delete`), Spanner and Redis adapters | ENG-12, ADR-9 |
| 4.2 | `forget_session(session_id)` and `forget_user(email)` (erasure request). Admin-only for other users. | `engine.py`, `v2.py` | ENG-12 |
| 4.3 | TTL policy: observations 30 d, rejected proposals 90 d, superseded versions configurable. Implemented as `ExpiresAt` set at write time, using Spanner row deletion policies. | `pipeline/remember.py:34-49`, `engine.reject`, Spanner events adapter | RET-01 |
| 4.4 | Analytics export without content: BigQuery federated or exported views carry ids, kinds and timings only. Set partition expiration on the legacy BigQuery tables. | `terraform/bigquery.tf` | ENG-12, ADR-6 |

**Dependencies.** Phase 2 (events in Spanner, tombstone table DDL added in 4.1 as an append-only DDL statement) and Phase 1 (transactions).

**Database migration.** Add `DeletionTombstones`. Backfill `ExpiresAt` on existing observation and rejected rows with a partitioned DML `UPDATE` (Spanner Partitioned DML suits large idempotent updates).

**Backward compatibility.** Receipt fields are additive. The default `cascade=True` changes semantics, so document it, and keep `cascade=False` for internal use only.

**Risks and rollback.**
- Over-deletion: deleting source events removes the provenance of sibling memories. This is accepted and recorded in the tombstone.
- Cascades cannot be undone. Stage it: one release logs only (computing what *would* be deleted), then enforce.

**Acceptance criteria and tests.**
- L4 is extended into a law: after `forget`, these return nothing:
  - store and index lookups for every version in the lineage;
  - event reads for the provenance event ids;
  - the embedding cache for the content hashes;
  - the recall cache.
- A tombstone exists and contains no `content` substring.
- The law runs on memory, Redis and Spanner.
- The erasure request test: `forget_user` leaves zero rows with that user's actor or scope in memories and events.

---

## Phase 5: Decommission and hardening (P2)

| # | Change | Files |
|---|---|---|
| 5.1 | Delete the legacy code: `src/common/spanner_client.py`, the telemetry write path, `src/pipeline/`, `src/studio/alpha_evolve.py`, `src/studio/eval_engine.py`, `src/evaluation/`, `src/common/antigravity_crawler.py` (→ CLI), the legacy routes and the compatibility shims (after a deprecation window). Remove the matching tests. | as listed, plus `tests/test_ui_service.py`, `tests/test_studio_*`, `tests/test_agent_raters.py`, `tests/test_spanner_client.py`, `tests/test_bq_summarization.py`, `tests/test_multi_session_dream_compaction.py` |
| 5.2 | Remove the two agent Cloud Run services and their IAM. | `terraform/cloud_run.tf:1-222,365-386`, `terraform/iam.tf` |
| 5.3 | Drop the legacy Spanner tables after a **30-day freeze** and a verified GCS export (`gcloud spanner databases export` or a Dataflow export). Use append-only DDL `DROP TABLE` statements. | `terraform/spanner.tf`, `sql/spanner_schema.sql` (delete) |
| 5.4 | Scale out: `max_instances` sized by load test, session affinity off, SSE job state read from Spanner. | `terraform/cloud_run.tf:229-236` |
| 5.5 | Packaging: one version source. Extras `everstate[redis,gcp,agents,mcp]`. Make the core depend only on `pydantic` and `httpx`. Replace `src.*` imports with package imports. | `pyproject.toml`, `src/everstate/__init__.py:14`, `server.py:69` |
| 5.6 | Benchmark rigor:<br>- a public long-memory benchmark subset (for example LongMemEval) alongside the internal set;<br>- end-to-end latency including embedding, with concurrent clients;<br>- the Redis and Spanner server versions recorded;<br>- at least 3 runs with confidence intervals;<br>- the EF and recall-agreement experiment committed as a script. | `benchmarks/` |
| 5.7 | CI: build the Docker image, run `terraform validate`/`fmt`, and run a nightly `live_gcp` job. | `.github/workflows/ci.yml` |

**Risks and rollback.**
- Table drops are the only irreversible step. They are gated by the export and the freeze window.
- Code deletions are reverted through git.

**Acceptance criteria.**
- No import of legacy modules remains.
- `terraform plan` is clean.
- CI covers lint, types, unit tests, Redis laws, the image build and Terraform validation.
- Published benchmark results include their intervals and environment.

---

## Risk register (cross-phase)

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Legacy user ids don't map to emails | High | Medium | Mapping file, quarantine tenant, log-only phase (0.5, 3A) |
| Spanner cost increase (indexes, events) | Medium | Medium | TTLs, cost estimate before 2.1, exact KNN (no Enterprise) |
| Retrieval quality changes after re-embedding | Medium | Medium | Shadow mode with golden-set comparison (3B) |
| Spanner emulator lacks vector function support | Medium | Low | Nightly live test instance |
| Third-party adapters break on port changes | Low | Low | `compat` mixin + deprecation window |
| Team bandwidth spread across seven route groups | High | Medium | Strict ordering; groups 5 and 7 can slip without blocking production readiness |

---

## Definition of "production-ready" for this project

All of the following hold:
- Phase 0–4 acceptance criteria pass in CI and staging.
- Restarting or scaling instances never loses memory.
- The authorization matrix and laws L1–L11 pass on the production adapters.
- A deletion request leaves no content in any plane we control.
- The README states only numbers that the repository can reproduce, with their caveats.

> **In plain words.**
> 1. Lock the doors (Phase 0).
> 2. Make the engine safe when many people use it at once (Phase 1).
> 3. Give it a real home in the cloud with proper company and team membership (Phase 2).
> 4. Move each old feature onto it one at a time, with an undo switch (Phase 3).
> 5. Make "delete" really delete (Phase 4).
> 6. Throw away the old code (Phase 5).
