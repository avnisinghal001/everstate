> **Historical (Phase 1 audit, before unification).** This describes the repository as it was at
> commit `c813f33`. The legacy system it audits has since been removed; see `docs/ARCHITECTURE.md`
> for the current design and `docs/PROGRESS.md` for what changed and how each finding was resolved.

# Everstate: Target Architecture

> Proposal from the Phase 1 audit. Nothing here is implemented yet.
> Principle: **one memory engine, one service, one system of record**. Add infrastructure only when a
> measurement shows a need.

---

## 1. Goals and non-goals

**Goals**
1. `src/everstate` is the *only* memory implementation. Every client goes through it: console, `/api/v2`, ADK agents, MCP and the coding-agent API.
2. Correct under concurrency: one ACTIVE version per `(tenant, scope, key)`, atomic store and index, no lost updates.
3. Real isolation: tenant membership, and team, agent and session ownership, enforced by one policy module and tested as a matrix.
4. Deletion that actually removes the data, with a receipt and a retention policy.
5. Durable in production. Fails fast if mis-configured.
6. Explainable in an interview: every component has a reason to exist.

**Non-goals (for now)**
- Microservices, Kafka, Pub/Sub fan-out, a graph database, Vertex Vector Search. Revisit each one only against a measured need (§10).
- AlphaEvolve-style automatic tuning, until the benchmark itself is trustworthy.
- Multi-region.

> **In plain words.** Make the new engine the single brain of the product, make it safe for many
> users at once, and keep the number of moving parts as small as possible.

---

## 2. Target picture

```mermaid
flowchart TB
  subgraph Clients
    SPA[Web console]
    API[API clients / SDK]
    MCPC[MCP clients]
    CODE[Coding agents]
  end
  subgraph Service["Cloud Run: everstate (one service, N instances, stateless)"]
    MW[Auth middleware<br/>Firebase / OIDC / IAP]
    AZ[authz.py<br/>authorize(principal, action, scope)]
    V2[/api/v2 routes/]
    COMPAT[/api/v1/memory compat shim/]
    AG[ADK agents in-process<br/>tools bound to principal]
    ENG[Everstate engine<br/>pipelines + ports]
    MCPH[MCP over HTTP or stdio<br/>calls /api/v2]
  end
  subgraph Data
    SP[(Spanner<br/>EverstateMemories · EverstateEvents<br/>Tenants · Memberships · Teams)]
    RD[(Memorystore Redis<br/>recall cache · embedding cache · generations)]
    VX[Vertex AI<br/>gemini-embedding · Gemini]
    BQ[(BigQuery<br/>analytics only, via federation/export)]
  end
  SPA & API & CODE --> MW --> AZ --> V2 & COMPAT --> ENG
  MCPC --> MCPH --> V2
  SPA --> AG --> ENG
  ENG --> SP & RD & VX
  SP -. federated query / scheduled export .-> BQ
```

What disappears:
- `src/common/spanner_client.py`, `src/common/telemetry.py` (as a write path) and `src/pipeline/bq_to_spanner_sync.py`.
- The Studio simulators (RBAC simulator, AlphaEvolve presets, PII flag).
- The two separate agent Cloud Run services.
- `ReplicatedStore` as a default.
- The legacy Spanner tables, after the migration window.

---

## 3. Architectural decisions

Each decision uses the same format: **Decision**, **Why**, **Alternatives**, **Trade-offs**, **In plain words**.

### ADR-1: A modular monolith, not microservices

- **Decision.** One FastAPI service hosts the console API, `/api/v2`, the coding-agent shim and the ADK agents (in-process runners). The engine is a library inside it.
- **Why.**
  - The two agent services exist today only to be called from the console. The console already falls back to running them locally (`server.py:325-345`).
  - Separate services add an OIDC hop, two deploys and two failure modes, and the load gives no reason for them.
  - The engine's ports already give us the module boundary that microservices would give.
- **Alternatives.**
  - (a) Keep three services: independent scaling of agents, at the cost of more ops.
  - (b) Split out a "memory service" now: only useful if other teams or languages need it.
- **Trade-offs.** A heavy agent request shares CPU with API requests. Mitigate with Cloud Run concurrency limits, and split later if traces show contention.
- **In plain words.** One program with clean internal sections is easier to run, debug and explain than three programs talking over the network, and nothing today needs three.

### ADR-2: The engine is the only memory implementation (strangler-fig migration)

- **Decision.**
  - Every legacy memory route is either re-implemented as a thin adapter over `Everstate`, or deleted.
  - `SpannerPreferenceClient` is retired once nothing imports it.
- **Why.** Two implementations means two sets of bugs, two data models and governance that only half the product obeys. The engine is already isolated (nothing in the legacy tree imports it except `v2.py`), so routes can move one at a time.
- **Alternatives.**
  - (a) Big-bang rewrite: high risk, nothing shippable mid-way.
  - (b) Keep legacy and bolt fixes on: it multiplies the debt.
- **Trade-offs.** There is a temporary compatibility layer and a data backfill (MIGRATION_PLAN Phase 3).
- **In plain words.** Replace the old system piece by piece behind the same doors, so users never see a "switch-over day".

### ADR-3: Spanner is the system of record, with colocated **exact** vector search first

- **Decision.**
  - Profile `gcp` becomes: `store=spanner`, `index=spanner`, `spanner_search=exact`, `serving=direct`, `cache=redis`, `events=spanner` (ADR-6), `embedder=vertex`, `llm=gemini`.
  - Add a covering secondary index so exact KNN scans only the caller's scopes:
    ```sql
    CREATE INDEX EverstateMemoriesByScope
      ON EverstateMemories(TenantId, ScopeKey, Status)
      STORING (Kind, MemKey, Embedding, ExpiresAt, UpdatedAt, Confidence);
    ```
- **Why.**
  - **Colocated** means the vector lives in the same row as the memory. Store and index are then one write in one transaction, which removes ENG-02 entirely.
  - **Exact** KNN needs no Enterprise edition and no index training or rebuilds (audit ENG-13, research R1). It is strongly consistent: a memory is searchable the moment its transaction commits.
  - Recall is always restricted to about three scopes (user, org, optionally a team), so a typical candidate set is hundreds of rows, and up to low thousands for a heavy user. At 1k rows, a query reads about 3 MB of vectors, which is acceptable at tens of queries per second. Embedding latency (about 50–90 ms) dominates the request anyway (audit PERF-02). §9 and §10 define when this stops being true and when to switch to ANN.
  - The `EverstateMemories` table **does not exist in production yet** (audit OPS-04). We can choose the right schema now at zero migration cost.
- **Alternatives.**
  - (a) Spanner ANN (`APPROX_COSINE_DISTANCE`) needs Enterprise, a global index across tenants and periodic rebuilds. Switch when one scope set passes roughly 50k vectors; the adapter already supports it.
  - (b) Cloud SQL or AlloyDB with pgvector is cheaper at small scale, a familiar stack and has HNSW. For a greenfield project this would be my default. We keep Spanner because it is provisioned, the adapter exists and its TTL policy and serializable transactions fit our needs.
  - (c) Redis as the primary index (today's `gcp` default) is the fastest at retrieval, but it requires dual writes (ENG-02, ENG-03) to save around 5–20 ms of a request that takes 100 ms or more.
- **Trade-offs.**
  - The covering index stores embeddings twice. That is roughly 3 KB × rows of extra storage; at 1M rows it is about 3 GB, which is acceptable.
  - Exact scan cost grows linearly with rows per scope set. Monitor p95 and switch to ANN (a) when it is exceeded.
- **In plain words.** Keep the memory and its "search fingerprint" in the same database row, so saving and becoming searchable happen together. Search by checking every candidate in the user's own folders. That is plenty fast at our size and avoids a second database that can drift out of sync.

### ADR-4: Concurrency control with database transactions inside the store port

- **Decision.**
  - Add one method to the `MemoryStore` port:
    ```python
    async def write_versioned(self, tenant_id: str, incoming: Sequence[Memory],
                              plan: Callable[[list[Memory], Memory], VersionPlan]) -> WriteResult: ...
    ```
  - The store opens a transaction, reads the ACTIVE rows for each `(scope, key)`, calls the pure function `plan` (supersession logic moved out of `Reconcile`), and writes the superseded and new rows in the **same** transaction.
  - Implementations:
    - **Spanner:** `database.run_in_transaction`. Read-write transactions are serializable and lock what they read, so two writers on the same key serialize and the second one sees the first. The transaction is retried automatically on abort.
    - **Redis (dev / `redis` profile):** a Lua script, or `WATCH` on the `es:k:{t}:<key>` set followed by `MULTI`/`EXEC`. All keys share the `{tenant}` hash tag, so this works in cluster mode.
    - **In-memory:** hold the existing `asyncio.Lock` across read and write.
  - Feedback becomes an atomic counter update:
    - Spanner: `UPDATE … SET Helpful = Helpful + 1` (dedicated columns, not JSON);
    - Redis: `HINCRBY`.
- **Why.** This fixes ENG-01, ENG-04 and ENG-06 at the only layer that can guarantee them. The core still never imports an SDK.
- **Alternatives.**
  - (a) A distributed lock in Redis: weaker guarantees, and one more component to reason about.
  - (b) Optimistic `version` compare-and-set without a transaction: workable, but each adapter needs a retry loop, and the transaction gives this for free on Spanner.
  - (c) A `MemoryHeads(TenantId, ScopeKey, MemKey)` pointer table: useful if ANN or other stores need it later; not needed with Spanner serializability.
- **Trade-offs.** The port gets more complex, and `testing.check_store` must gain a concurrency check.
- **In plain words.** "Check what exists, then save" must happen as one indivisible step, or two people can both believe they saved the latest version. Databases already offer this ("transactions"), so we use it.

### ADR-5: Redis is a cache, not a second source of truth

- **Decision.**
  - Memorystore holds the recall result cache, the embedding cache and the generation counters only.
  - `ReplicatedStore` and the Redis index are not used in `gcp`.
  - Use `MGET` in `CachedEmbedder`.
  - Invalidation runs in a `finally` block *before* emitting events.
- **Why.** Caches can be lost without harm, because generation counters make stale entries unreachable. A replica of the system of record needs versioning, leases and repair (ENG-03, research R5).
- **Alternatives.**
  - (a) No Redis at all: simpler, but then every recall pays the Vertex embedding call (about 20–60 ms) and the cache-hit path disappears.
  - (b) Keep the replica, with version-checked writes (`HSET` only if the incoming `version`/`updated_at` is newer, via Lua) and short TTLs. Do this only if a measured p95 target cannot be met with ADR-3.
- **Trade-offs.**
  - Cloud Run needs a VPC connector or Direct VPC egress to reach Memorystore.
  - If Redis is down, recall still works: cache misses just fall through.
- **In plain words.** Redis remembers recent answers to save time. If it forgets, nothing breaks; answers just take a few milliseconds longer.

### ADR-6: One event store in Spanner (transactional outbox); BigQuery for analytics only

- **Decision.**
  - New table:
    ```sql
    CREATE TABLE EverstateEvents (
      TenantId STRING(128) NOT NULL, SessionKey STRING(320) NOT NULL,   -- owner-namespaced (ADR-7)
      Ts TIMESTAMP NOT NULL OPTIONS (allow_commit_timestamp=true), EventId STRING(64) NOT NULL,
      Kind STRING(32) NOT NULL, Actor STRING(320) NOT NULL, ScopeKey STRING(320),
      Payload JSON, ExpiresAt TIMESTAMP,
    ) PRIMARY KEY (TenantId, SessionKey, Ts, EventId),
      ROW DELETION POLICY (OLDER_THAN(ExpiresAt, INTERVAL 0 DAY));
    ```
  - `EventLog.read` gains `session_key` and `actor` filters, so consolidation reads one session's rows by primary-key prefix. That is one contiguous range scan, and it fixes ENG-07, ENG-08 and ENG-09.
  - `memory.written` and `forget` events are written **in the same transaction** as the memory rows. This is the outbox pattern (R7): an audit record exists if and only if the change committed.
  - `recall` events are fire-and-forget (batched, non-fatal), which fixes PERF-01.
  - Analytics: BigQuery reads Spanner through federated queries or a scheduled export. The exported event copies omit `Payload.text`, so deletion only has to happen in one place.
- **Why.**
  - The current design has three event stores: BigQuery `agent_logs`, `MemoryObservationEvents` and the engine `EventLog`.
  - Consolidation needs fast, session-scoped, strongly consistent reads, which a BigQuery query job does poorly (latency, cost, no deletes for ~30 min after `insertAll`, research R3).
- **Alternatives.**
  - (a) Keep BigQuery as the event log, but use the Storage Write API and session-partitioned queries. That still means seconds of latency and a per-query cost.
  - (b) Redis Streams: fast but not durable enough to be the system of record.
  - (c) Pub/Sub plus a subscriber: an extra moving part with no consumer that needs it today.
- **Trade-offs.** Spanner storage cost for events. Bound it with the TTL: observations 30 days, audit events 400 days. Both are configurable per tenant.
- **In plain words.** Keep the activity log next to the memories, in the same database, so a session's history can be read in one quick lookup and deleted in one place. Copy anonymised numbers to BigQuery for dashboards.

### ADR-7: Explicit tenancy, membership and one authorization function

- **Decision.**
  - Tables:
    ```sql
    Tenants(TenantId PK, Name, CreatedAt)
    TenantDomains(Domain PK, TenantId)                    -- corporate domain claim (verified by an admin)
    Memberships(TenantId, Email, Role) PK (TenantId, Email)   -- Role: member | admin
    Teams(TenantId, TeamId, Name) ; TeamMembers(TenantId, TeamId, Email)
    Agents(TenantId, AgentId, OwnerEmail)
    ```
  - Tenant resolution, in order:
    1. An explicit `X-Everstate-Tenant` header, validated against `Memberships`.
    2. Otherwise the caller's single membership.
    3. Otherwise a `TenantDomains` match: corporate domains keep today's behaviour.
    4. Otherwise a **personal tenant** `personal:<email>`. No more shared `gmail.com` tenant (V2-03).
  - Session scope ids are namespaced on the server: `session:<email>/<client_session_id>`. A caller cannot name another user's session, so V2-01 and ENG-09 are impossible by construction.
  - One pure function, `authorize(principal, action, scope) -> Allow|Deny(reason)`, lives in `src/everstate/policy.py`. It has no I/O; membership facts are passed in. Every route calls it. Rules:

    | Scope | read (recall) | write | promote/reject | delete | feedback |
    |---|---|---|---|---|---|
    | user:<self> | ✓ | ✓ ACTIVE | ✓ | ✓ | ✓ |
    | user:<other> | ✗ | ✗ | ✗ | ✗ | ✗ |
    | session:<self>/… | ✓ | ✓ ACTIVE (TTL) | n/a | ✓ | ✓ |
    | team:<member> | ✓ | PROPOSED | team admin / tenant admin | admin | ✓ |
    | team:<non-member> | ✗ | ✗ | ✗ | ✗ | ✗ |
    | agent:<id> | owner, admin, or the agent principal | PROPOSED | admin | admin | owner |
    | org:<tenant> | ✓ | PROPOSED | admin | admin | ✓ |

  - `EVERSTATE_ADMINS` becomes a bootstrap-only seed for the first admin.
- **Why.** Isolation must be a data fact, not a string convention, and a single decision function can be tested exhaustively as a table.
- **Alternatives.**
  - (a) Keep tenant = domain: simple, but it fails for consumer domains and multi-tenant companies.
  - (b) An external authorization service (OPA, SpiceDB): powerful, but a new dependency for about a dozen rules. Revisit if policies become user-editable.
  - (c) Firebase custom claims for roles: fast to check, but role changes need a token refresh, and they still need a data store.
- **Trade-offs.** One membership lookup per request. Cache it per process for 60 s, and invalidate on role change through a generation counter.
- **In plain words.** A user belongs to a company because a record says so, not because of their email ending. One small function answers "may this person do this to that folder?", and it is tested with a grid of every combination.

### ADR-8: Consolidation is synchronous with guards now and a queued job later

- **Decision.**
  - `POST /api/v2/sessions/{id}/end` runs consolidation inline:
    - an LLM timeout of 30 s, plus retries with jitter on 429/503 (ENG-16);
    - an idempotency record `ConsolidationRuns(TenantId, SessionKey, HighWaterEventId, Status, ProposalIds)`, so a retry returns the same result without a second LLM call.
  - Later (P2) it moves to Cloud Tasks, with the HTTP call returning `202 Accepted`.
- **Why.** Sessions are small, the user wants to see proposals immediately, and a queue is an extra component without demonstrated need.
- **Alternatives.**
  - (a) Cloud Tasks now: more robust to long LLM calls; more infrastructure.
  - (b) The current in-process `StudioJobRunner`: it dies with the instance, so it is unsafe once there are N instances.
- **Trade-offs.** Request latency includes one LLM call (2–10 s). That is acceptable for an explicit "end session" action.
- **In plain words.** When a chat ends, summarise it right away and show the suggestions. If the request is retried, return the same answer instead of asking the AI again.

### ADR-9: Deletion cascades and leaves a content-free tombstone

- **Decision.** `forget(tenant, actor, ids, *, cascade=True)`:
  1. Expand the ids to the full **version lineage**: walk `Supersedes` both ways within `(tenant, scope, key)`.
  2. In one transaction, delete the memory rows. Delete source events by `provenance.event_ids` (and the whole session when `forget_session=True`), and write a `forget` tombstone: ids, key hashes, actor and time. The tombstone contains **no content**.
  3. After commit:
     - bump the generation (recall cache);
     - delete the embedding-cache keys for each deleted content hash;
     - if a non-colocated index is configured, delete there and record its count.
  4. Return the receipt with a count per plane, including `events`, `versions` and `embedding_cache`.

  Retention, all as row TTL:
  - observations: 30 days;
  - rejected proposals: 90 days;
  - superseded versions: N days (configurable, 0 = immediate).
- **Why.** It closes ENG-12. "Delete" must mean that the content is gone from every place we control.
- **Alternatives.** Soft delete (status = deleted): easy to undo, but it fails "right to erasure". Use it only as a short undo window, if at all.
- **Trade-offs.** Deleting the source events also removes context that other memories from the same session were derived from. Their provenance then points to deleted events, which is acceptable and recorded in the tombstone.
- **In plain words.** Deleting a memory also deletes its older versions and the chat lines it came from. We keep only a note that a deletion happened, never what was deleted.

### ADR-10: Embeddings: one production model, an explicit migration path

- **Decision.**
  - Production: Vertex `gemini-embedding-001` at 768 dimensions (Matryoshka cut, renormalised). Local: Ollama EmbeddingGemma 768. Tests: the hashing embedder.
  - Every row records `EmbeddingModel`, and recall filters candidates to the active model.
  - A model change runs `reindex --re-embed` as a resumable job (batch, checkpoint by `UpdatedAt`) and flips an `active_embedding_model` setting when coverage reaches 100%.
  - Retries with exponential backoff and timeouts are added in `VertexEmbedder`.
- **Why.** Mixed-model vectors silently corrupt similarity (EMB-MODEL), and the legacy embeddings are unusable (LEG-02). The backfill re-embeds them.
- **Alternatives.** A separate column per model (dual-write during migration). This is cleaner for zero-downtime switches; do it if a switch is ever needed under load.
- **In plain words.** Every memory remembers which "fingerprint machine" made its fingerprint. When we change machines, we re-fingerprint everything before switching searches over.

### ADR-11: Identity-bound agent and MCP integration

- **Decision.**
  - ADK agent tools close over the authenticated principal through the tool context or session state. There is **no `user_id` parameter** in any tool signature. Tools are `recall_memory(query)` and `propose_memory(key, content, kind)`; the latter writes PROPOSED, or ACTIVE in user scope.
  - Optionally, Everstate is exposed as an ADK memory service so agents use the framework's standard memory interface (check this against the pinned ADK version).
  - MCP server: a thin client of `/api/v2` (HTTP transport with OIDC, or stdio carrying a user token). Tools: `recall`, `remember` (user and session scopes only), `observe`, `end_session`, `list_proposals`. **No promote tool.**
  - The coding-agent API `/api/v1/memory/*` becomes a compatibility shim:
    - `/mem/personal` → `user:<email>`;
    - `/mem/project` → `team:repo:<repo_id>` (team membership = repo access list);
    - `/mem/org` → `org:<tenant>`.
    Symbol and rename metadata is stored in `Memory.metadata`, and observations become `observe`.
- **Why.** It removes LEG-06 and LEG-07. Agents are the main poisoning vector (research R4), so they get the least privilege.
- **In plain words.** The AI assistant can only ever read and write the memories of the person it is talking to, and it can only *suggest* company-wide rules, never approve them.

### ADR-12: Configuration safety and observability

- **Decision.**
  - On startup, if `K_SERVICE` is set and any port resolves to an in-process adapter (`memory`, `hashing`, `offline`), **refuse to start** unless `EVERSTATE_ALLOW_EPHEMERAL=true`.
  - `AUTH_DEV_BYPASS` defaults to false.
  - Terraform owns the env vars: remove `env` from `ignore_changes`.
  - Emit OpenTelemetry spans per pipeline stage. `Pipeline.run` already measures them, so each stage becomes a span.
  - Metrics:
    - recall p50 and p95 (including embedding);
    - cache hit rate;
    - consolidation accepted/rejected by reason;
    - authorization denials;
    - transaction aborts and retries.
  - `/api/v2/health` reports the profile and fails readiness on an ephemeral profile in Cloud Run.
- **Why.** OPS-01 happened because nothing noticed. A misconfiguration should be a crash at deploy time, not silent data loss.
- **In plain words.** If the server is about to run in "forgetful demo mode" in production, it refuses to start, so someone notices.

### ADR-13: Horizontal scaling once state is external

- **Decision.**
  - After legacy removal (no process dicts, no in-memory job runner, no local sessions in prod), set `min_instances=1` (no cold start for the first user) and `max_instances` to whatever load tests justify.
  - Turn off session affinity.
  - SSE progress (if kept) reads job state from Spanner.
- **Why.** OPS-03: the single-instance limit is an artefact of legacy state, not a requirement.
- **In plain words.** Once nothing important lives in one server's memory, we can run as many copies as needed.

---

## 4. Target data model (Spanner, GoogleSQL)

```sql
-- Memories (engine). PK kept tenant-first; ByScope index serves exact KNN per scope.
CREATE TABLE EverstateMemories (
  TenantId STRING(128) NOT NULL, MemoryId STRING(64) NOT NULL,
  ScopeKey STRING(320) NOT NULL, ScopeLevel STRING(16) NOT NULL,
  Kind STRING(16) NOT NULL, MemKey STRING(256) NOT NULL, Content STRING(MAX) NOT NULL,
  Confidence FLOAT64 NOT NULL, Status STRING(16) NOT NULL,
  Embedding ARRAY<FLOAT32>(vector_length=>768), EmbeddingModel STRING(128),
  Helpful INT64 NOT NULL DEFAULT (0), Unhelpful INT64 NOT NULL DEFAULT (0),     -- atomic feedback (ADR-4)
  Doc JSON NOT NULL, CreatedAt TIMESTAMP NOT NULL, UpdatedAt TIMESTAMP NOT NULL,
  ExpiresAt TIMESTAMP, Supersedes STRING(64), Version INT64 NOT NULL,
  LegacySource STRING(256),                                                        -- migration provenance
) PRIMARY KEY (TenantId, MemoryId),
  ROW DELETION POLICY (OLDER_THAN(ExpiresAt, INTERVAL 0 DAY));
CREATE INDEX EverstateMemoriesByKey   ON EverstateMemories(TenantId, ScopeKey, MemKey, Status);
CREATE INDEX EverstateMemoriesByScope ON EverstateMemories(TenantId, ScopeKey, Status)
  STORING (Kind, MemKey, Embedding, EmbeddingModel, ExpiresAt, UpdatedAt, Confidence, Helpful, Unhelpful);

-- Events (ADR-6), ConsolidationRuns (ADR-8), Tenants/TenantDomains/Memberships/Teams/TeamMembers/Agents (ADR-7)
-- DeletionTombstones(TenantId, TombstoneId, Ts, Actor, MemoryIds ARRAY<STRING(64)>, KeyHashes ARRAY<STRING(64)>)
```

Note that the `ByKey` index now includes `ScopeKey`. Today's `(TenantId, MemKey)` (`spanner.py:58`) forces a scan across scopes on every reconcile.

---

## 5. Port changes (minimal)

| Port | Change | Reason |
|---|---|---|
| `MemoryStore` | `+ write_versioned(...)` (ADR-4); `+ incr_feedback(tenant, ids, helpful)`; `+ lineage(tenant, ids)` | Atomic supersession and feedback; cascade delete |
| `EventLog` | `read(..., session_key=None, actor=None)` with a contract of **oldest-first and the newest `limit`**; `+ delete(tenant, event_ids)`; `+ append_many` | ENG-07/08/09; deletion; batching |
| `Cache` | `+ get_many` (default loops over `get`) | `MGET` for the embedding cache |
| `VectorIndex` | unchanged | `colocated=True` in `gcp` |
| *(new, outside the core)* `policy.authorize` | pure function | ADR-7 |

The contract kit (`everstate/testing.py`) gains:
- a concurrency check (two writers → exactly one ACTIVE);
- the event `limit` semantics;
- session filtering;
- the delete cascade.

---

## 6. Request flows in the target

**Recall** (p50 budget about 60–120 ms, dominated by the embedding call):
1. Auth, then tenant and membership resolution (cached).
2. `authorize(read, scopes)`.
3. Recall cache check (Redis). The key includes the generation.
4. Embedding cache `MGET`; on a miss, Vertex (timeout 2 s, retry once).
5. Spanner exact KNN over `ByScope`, then hydrate, score and arbitrate.
6. Cache set.
7. The recall event is queued (non-fatal).

**Remember**:
1. `authorize(write)`, which decides ACTIVE or PROPOSED.
2. Embed.
3. **One Spanner transaction:** read the active rows for `(scope, key)`, plan supersession, write rows, write the `memory.written` events.
4. `finally`: bump the generation.

**End session**:
1. Idempotency check (`ConsolidationRuns`).
2. Read `EverstateEvents` by `(TenantId, SessionKey)` prefix.
3. LLM extract (JSON schema), then ground, gate and dedupe.
4. Write the proposals with `remember` (PROPOSED).
5. Record the run.

---

## 7. What happens to each legacy capability

| Capability | Target home |
|---|---|
| Chat with Interview / Preference agents | In-process ADK agents with ADR-11 tools; chat history persisted as `observe` events |
| Preferences / scoped memories | `EverstateMemories` (backfilled; MIGRATION_PLAN Phase 3) |
| Dream Harvest | `end_session` consolidation. The NREM stats (tool counts, error loops) can become an optional extra prompt section. |
| Studio review (stage/commit) | `/api/v2/proposals` UI (approve, reject, edit-then-approve = reject + new proposal) |
| Consensus promotion | A scheduled job that creates **org proposals** when N users have the same key and value. It never promotes on its own. |
| Audit ledger | `EverstateEvents` (outbox) + `DeletionTombstones` |
| Eval Engine / Optimize | `benchmarks/` run in CI with published, versioned results; the console shows them read-only |
| RBAC simulator / PII flag / AlphaEvolve | Removed. Real roles come from ADR-7. PII redaction, if wanted, becomes a `normalize` stage with tests. |
| Antigravity import | CLI `everstate import-transcripts` → `observe` |
| `/api/v1/memory/*` | Compatibility shim over the engine (ADR-11) |
| MCP | Thin `/api/v2` client (ADR-11) |

---

## 8. Security posture summary

| Threat | Control |
|---|---|
| Cross-tenant read/write | Tenant-first keys + `_guard` + membership-resolved tenant (ADR-7) |
| Cross-user read/write within a tenant | `authorize` matrix + server-namespaced session ids |
| Memory poisoning (OWASP ASI06) | Shared scopes are PROPOSED-only; grounding gate; provenance; agents cannot promote; per-actor session consolidation |
| Session hijack | Firebase session cookies (unchanged), revocation checks |
| Misconfigured prod | Startup refusal (ADR-12); bypass opt-in |
| Data subject erasure | Cascade forget + TTLs + content-free analytics (ADR-6, ADR-9) |

---

## 9. Capacity reasoning (to defend the design)

These are assumptions to validate with load tests, not measurements:
- Per user: about 200–2,000 memories. Per tenant: about 1k users, so up to about 2M rows in total.
- One recall scans `user + org + one team`, roughly 0.5k–5k rows. Reading 5k × 768 float32 (~15 MB) from Spanner per query would be too much at high QPS. That is why recall must stay scope-bounded, and why §10 defines the switch to ANN.
- Embedding cache hit rate on repeated agent questions is expected to be high. With the recall cache (60 s) it absorbs bursts.

---

## 10. When to add infrastructure (decision triggers)

| Add | Only when |
|---|---|
| Spanner ANN (Enterprise) | p95 KNN exceeds 50 ms, or any scope set exceeds about 50k vectors |
| Redis hot replica (ADR-5 alternative b) | A p95 target below the embedding time is required **and** cache hit rate is low |
| Cloud Tasks for consolidation | p95 end-session exceeds 15 s, or timeouts exceed 1% |
| Separate agent service | Agent CPU starves API latency in traces |
| External policy engine | Policies become user-defined or ABAC-heavy |
| Vertex Vector Search | Above 10^7 vectors per index with streaming updates |
