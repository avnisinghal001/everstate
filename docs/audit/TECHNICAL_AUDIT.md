> **Historical (Phase 1 audit, before unification).** This describes the repository as it was at
> commit `c813f33`. The legacy system it audits has since been removed; see `docs/ARCHITECTURE.md`
> for the current design and `docs/PROGRESS.md` for what changed and how each finding was resolved.

# Everstate: Technical Audit

> Phase 1, read-only. No application code was changed.
> Companion documents: `CURRENT_ARCHITECTURE.md` (what exists), `TARGET_ARCHITECTURE.md` (where to go),
> `MIGRATION_PLAN.md` (how to get there).

## 0. How to read this document

Every finding has an ID, a severity and a **status**:

| Status | Meaning |
|---|---|
| **CONFIRMED** | Traced in code; the failure follows from the lines cited. Where marked *(ran)*, it was also observed by running something. |
| **RISK** | The code allows it, but it depends on configuration, scale or timing that this audit did not reproduce. |
| **CLAIM GAP** | Documentation says something the code does not do, or that the evidence does not support. |

Severity: **Critical** (data loss or a security boundary broken in the default production path) ·
**High** (security or correctness defect likely to bite) · **Medium** (bites at scale or under failure) ·
**Low** (hygiene).

---

## 1. Executive summary

**The new engine is well designed. The product does not use it, and the version that is deployed is configured to lose data.**

Top ten findings, in priority order:

| # | ID | Finding | Severity | Status |
|---|---|---|---|---|
| 1 | OPS-01 | Production `/api/v2` runs the `local` profile, so memories live in process RAM and are lost when the instance scales to zero | Critical | CONFIRMED |
| 2 | LEG-01 | Legacy routes take `user_id` from the URL or body, so any allow-listed user can read or modify any other user's memory | Critical | CONFIRMED |
| 3 | V2-01 | `/api/v2` team, agent and session scopes have no membership check. Any tenant user can read them, and can write ACTIVE session memories into another user's session | High | CONFIRMED |
| 4 | ENG-09 | Consolidation filters events by `session_id` only, not by actor, so another user's text can become *your* proposals | High | CONFIRMED |
| 5 | LEG-04 | Dream Harvest computes "certification" and then writes every extracted preference anyway | High | CONFIRMED |
| 6 | LEG-02 | Legacy "embeddings" use Python's salted `hash()`, so vectors differ between processes | High | CONFIRMED |
| 7 | ENG-01 | Supersession is check-then-write without a transaction, so concurrent writes create two ACTIVE versions | High | CONFIRMED |
| 8 | ENG-12 | `forget` leaves superseded versions, source events, embedding cache entries and legacy copies behind | High | CONFIRMED |
| 9 | OPS-04 | The `gcp` profile cannot run on the Terraform-provisioned infrastructure: no `EverstateMemories` table, no Enterprise edition for ANN, no Memorystore | High | CONFIRMED |
| 10 | DOC-01 | The README's governance claims describe the engine, but the UI, MCP and agents run on legacy paths that bypass that governance | High | CLAIM GAP |

What is genuinely strong (keep it, and say so in interviews):

- Core/adapter separation, enforced by an AST test (`tests/everstate/test_architecture.py:32`).
- The Firebase session-cookie verification (`src/common/firebase_session.py`). It checks the signature, issuer, audience, expiry, `email_verified`, provider and revocation, and fails closed.
- Supersede-not-overwrite versioning and digest-based idempotent writes.
- The grounding gate on consolidation, and proposals that cannot be recalled.
- O(1) cache invalidation with generation counters.
- The adapter contract kit (`src/everstate/testing.py`).

> **In plain words.** The new engine's ideas are right. But (a) it is not connected to the
> product, (b) the copy in production forgets everything on restart, and (c) the old code the
> product really uses lets any logged-in user see everyone's data.

---

## 2. Feature inventory: legacy vs new

The columns answer the brief:
- **Where** is it implemented?
- **Called by** what?
- **E2E**: does it work end to end?
- **State**: is it duplicated, incomplete or unused?
- **Decision**: keep, migrate, rewrite or remove?

| Feature | Legacy implementation | New implementation | Called by | E2E today | State | Decision |
|---|---|---|---|---|---|---|
| Write a memory or preference | `spanner_client.upsert_user_preference` (`:435-509`), `upsert_scoped_memory` (`:878`) | `Everstate.remember` (`engine.py:104-129`) | Legacy: Chat, Studio, agents, MCP. New: `/api/v2/memories` | Legacy works but overwrites in place and has no tenant. New works, but stores in RAM in prod. | Duplicated | **Migrate** to the engine |
| Scope hierarchy (org/team/agent/user) | `ScopedMemories`, `_normalize_scope` with `*:default` ids (`:641-655`) | `Scope`, `ScopeLevel` (`models.py:26-68`) + arbitration (`recall.py:120-140`) | Studio, v1 API / v2 | Both run | Duplicated; legacy has no tenant | **Migrate** |
| Retrieval | `search_user_preferences` (`:310-386`), `federated_scoped_lookup` (`:1301`), v1 keyword recall (`server.py:5295-5349`) | Recall pipeline | Chat, agents, MCP, v1 / v2 | Legacy is broken (LEG-02); v1 does keyword matching only | Duplicated, three variants | **Rewrite** callers onto `recall` |
| Session consolidation ("Dream") | `bq_to_spanner_sync.py` NREM/REM + certification | `consolidate` pipeline | `/api/harvest*`, Studio jobs / `/api/v2/sessions/{id}/end` | Legacy writes ungated (LEG-04) | Duplicated | **Migrate**: keep the NREM trace stats as an optional extract hint; drop the legacy write path |
| Approval / promotion | Studio stage/commit (`:2844-3156`), `promote_memory` (`:1624`), consensus (`:1670`) | `proposals` / `promote` / `reject` (`engine.py:216-238`) | Studio UI / `/api/v2/proposals/*` | Legacy works without roles; v2 has an env-var admin list | Duplicated | **Migrate** the UI onto v2 proposals; **remove** the `.mem` file-tree metaphor |
| Cross-user consensus promotion | `detect_and_promote_consensus` (`:1670`) | None | Studio | Runs | Legacy only | **Rewrite** as a *proposal generator* (never auto-promote) |
| Feedback / utility | `update_memory_helpfulness_tally` (`:3157`) | `feedback` + Beta posterior (`engine.py:240`, `recall.py:48`) | Studio / v2 | Both run | Duplicated | **Migrate**, then fix ENG-04 |
| Deletion | `delete_scoped_memory` (`:1239`), Studio reset (`server.py:1141`) | `forget` + receipt (`engine.py:289-300`) | Studio / v2 | Partial (ENG-12) | Duplicated | **Rewrite** `forget` to cascade |
| Event capture | `BigQueryTelemetrySink` (`telemetry.py`), transcript ingest, `MemoryObservationEvents` (v1) | `observe` + `EventLog` port | Chat, ingest, v1 / v2 | Both run | Duplicated, three event stores | **Migrate** to one event store (Target §5) |
| Chat agents (Interview, Preference) | ADK agents + services | None | Chat page | Run; identity chosen by the LLM (LEG-06) | Legacy only | **Keep** the agents and **rewrite** their tools onto the engine with bound identity |
| MCP server | `mcp_server/server.py` | None | IDE agents | Runs; no identity binding | Legacy only | **Rewrite** over the engine (Target §7) |
| Coding-agent memory API `/api/v1/memory/*` | `server.py:5236-5745` (symbols, renames, fault, inject, delta, dream) | None | External coding agents | Runs; `user:local` for everyone; blocks the event loop | Legacy only, **unique value** | **Rewrite** on the engine (code-aware metadata in `Memory.metadata`) |
| Research (web) | None | `research`, `recall_or_research` | `/api/v2/research` | Opt-in; untested live | New only | **Keep** (off by default) |
| Session working memory with TTL | None | `SESSION` scope + `expires_at` | v2 | Works | New only | **Keep** |
| Studio Eval Engine | `studio/eval_engine.py` | None | Studio Optimize | Runs over the broken legacy retrieval | Legacy only | **Rewrite** as an engine benchmark harness (reuse `benchmarks/`) |
| AlphaEvolve (MAP-Elites) | `studio/alpha_evolve.py` | None | Studio Optimize | Offline it returns **hard-coded presets** with canned rationales (`alpha_evolve.py:375-434`) | Legacy only, partly simulated | **Remove** for now; revisit after the benchmarks are trustworthy |
| RBAC policies + simulator | `spanner_client.evaluate_rbac_simulator` (`:3698`) | None | Studio Security | Simulation only, **never enforced** on any request | Legacy only | **Remove** the simulator; implement real authorization (Target §4) |
| PII scrubbing flag | `server.py:1727,1797,2091` | None | Studio ingest config | **The flag is stored and never applied** (no scrub function anywhere) | Dead setting | **Remove** the flag or implement it in `normalize` |
| Audit ledger | `memory_audit_ledger` | Event log (`memory.written`, `forget`…) | Studio / engine | Ledger covers Studio actions only; preference upserts are not ledgered (`spanner_client.py:435-509`) | Duplicated | **Migrate** to engine events with a durable audit table |
| Background jobs + SSE | `studio/job_runner.py` | None | Studio Jobs | Thread pool inside a single instance | Legacy only | **Keep** a minimal version for consolidation and reindex jobs; drop Studio-only job types |
| Antigravity import | `common/antigravity_crawler.py` | None | Studio Sessions | Reads the *server's* home directory | Legacy, dev-only | **Keep as a CLI** that calls `observe`; remove the HTTP route |
| Journey raters | `src/evaluation/*`, `scripts/rate_*` | None | Scripts | Rate UI strings, not memory quality | Legacy dev tooling | **Remove** (or move to `tools/`) |
| Auth (Firebase / OIDC / IAP) | `common/auth.py`, `firebase_session.py` | Reused by v2 through middleware | All routes | Works | Shared | **Keep**, plus OPS-02 |
| Web console | `web/` | None | Users | Calls legacy only | | **Migrate** page by page to v2 |
| Landing page | `landing/` | n/a | Public | Static | | **Keep**; fix its claims (DOC-*) |

---

## 3. Findings by area

### 3.1 Authentication and authorization

**AUTH-01: Firebase and OIDC verification is solid.** *Status: positive.*
`firebase_session.py:146-292` implements RS256 verification against Google certificates, plus checks on
`iss`, `aud`, `exp`, `iat`, `auth_time`, `email_verified`, provider `google.com` and revocation through
`accounts:lookup`, with a 55-minute stale grace (`:334-363`). The cookie is HttpOnly and SameSite=Lax
(`server.py:143-151`). Lax keeps cookies off cross-site POSTs, so JSON POST APIs are not exposed to classic CSRF.

**OPS-02: Auth bypass is on by default off Cloud Run.** *High · RISK (config-dependent)*
`is_local_dev_auth_allowed()` returns true unless `K_SERVICE` is set or `AUTH_DEV_BYPASS` is false. The default is
`"true"` (`firebase_session.py:89-93`). The middleware then authenticates every anonymous request as
`dev-admin@<first allowed domain>` (`server.py:187-190`). The same image run on GKE, a VM or docker-compose
(`docker-compose.yml:24-35` sets no auth variables) is fully open. The `K_SERVICE` guard is clever, but it
is a deny-list on the platform. *Fix:* default to off, and require an explicit `AUTH_DEV_BYPASS=true` plus a loopback bind.

**LEG-01: Legacy IDOR (insecure direct object reference), so any user can read or change any user's data.** *Critical · CONFIRMED*
- Reads: `GET /api/spanner/preferences/{user_id}`, `/guardrails/{user_id}` and `/summaries/{user_id}`
  (`server.py:800-818`) pass the URL value straight to the client.
- Chat: `ChatRequest.user_id` comes from the body (`server.py:216-224`), and the agents then read and write that user.
- `/api/mcp/execute` (`server.py:821`) runs MCP tools with a caller-chosen `user_id`.
- Destructive Studio routes have no role check: `/api/studio/reset` deletes arbitrary scopes (`server.py:1141-1155`), and so do memory delete/import and category delete.

The allowlist limits *who can log in*. Nothing limits *whose data* a logged-in user can touch.

**LEG-06: Agent tools let the LLM choose the identity.** *High · CONFIRMED*
`preference_agent/agent.py:21,48,57,103`: every tool takes `user_id` as a model-supplied argument. A prompt such as
"look up preferences for user X", or injected text in a transcript, can read or write another user's memory.
Identity must come from the session (ADK `ToolContext` / closure), never from tool arguments.

**LEG-07: The MCP server has no identity binding and can bypass governance.** *High · CONFIRMED*
The stdio server (`mcp_server/server.py:275-277`) runs with the host's Google credentials. Tools default to
`user_id="demo-user-42"` (`:56-58`). `promote_scoped_memory` (`:240`) lets any connected agent promote to
shared scopes. That contradicts "no ungated writes".

**V2-01: Team, agent and session scopes have no membership check.** *High · CONFIRMED*
- `resolve_scope` (`v2.py:63-70`) accepts any `scope_id` for team, agent or session.
- Session writes are **ACTIVE immediately**, because `SHARED` excludes SESSION (`v2.py:27,131-132`). A user who knows or guesses another user's session id can plant a memory that the other user's recall returns (`v2.py:144-146` accepts any `session_id`). That is memory poisoning (OWASP ASI06; §5 R4).
- Recall accepts arbitrary `team` and `agent` ids, so any tenant member can read any team's memories.

**V2-02: Ownership checks are incomplete.** *Medium · CONFIRMED*
- `_owned_or_admin` (`v2.py:180-185`) checks SHARED and USER scopes but **not SESSION**, so a user can delete or promote another user's session memories.
- `/api/v2/feedback` (`v2.py:206-210`) has no ownership check, so any tenant member can push up or down the ranking of any memory in the tenant, including org memories (bounded at ±0.1 of score).

**V2-03: Tenant = email domain.** *High · RISK (depends on allowlist)*
`v2.py:60`. Two problems:
1. Every consumer-domain user (gmail.com, outlook.com…) lands in one tenant and shares one `org:` scope.
   They can see each other's org proposals (`v2.py:172-177`) and promoted org memories.
2. A company cannot have two isolated tenants, or a contractor in a second tenant.
The default allowlist (`common/config.py:67`) is `example.com`, so this is latent until an operator allows consumer domains or `*`.

**V2-04: Admins live in an environment variable.** *Medium · CONFIRMED*
`EVERSTATE_ADMINS` (`v2.py:50-53`) is read on every call. It is not set by the deploy script, so in production no one can promote shared proposals. It is not per tenant, so an admin email is an admin of whichever tenant its domain maps to.

> **In plain words.** Login proves *who you are*, and it is done well. The missing piece is
> *what you are allowed to touch*. The old code trusts whatever user name the browser sends. The
> new API mostly gets this right, but it forgot to check team, agent and session ownership.

### 3.2 Tenant and user isolation

**ENG-ISO: Engine-level tenant isolation is correct.** *Positive · CONFIRMED (ran)*
- Every port call takes `tenant_id`.
- The store primary keys are tenant-first, and Redis keys use a `{tenant}` hash tag (`redis/client.py:35-51`).
- `_guard` raises `TenantViolation` on cross-tenant writes (`engine.py:98-101`).
- `test_L1_tenant_isolation` passes (`tests/everstate/test_laws.py:32`).
- Hydrate re-filters by scope (`recall.py:83-94`), which gives defence in depth.

**LEG-ISO: Legacy has no tenant concept.** *Critical · CONFIRMED*
- `ScopedMemories` PK `(ScopeType, ScopeId, MemoryKey)` (`sql/spanner_schema.sql:23-38`).
- Default ids `org:default`, `team:default` (`spanner_client.py:641-655`).
- v1 personal scope is `user:local` for every caller (`server.py:5123-5131`).
- Every deployment is single-tenant by construction.

**ENG-RECALL-ALL: An empty scope list searches the whole tenant.** *Low · RISK*
`Hydrate` treats an empty `scopes` as "no filter" (`recall.py:89-92`). v2 always passes scopes, but any future
caller that forgets them would read every user's memories in the tenant. *Fix:* make scopes mandatory at the engine boundary.

### 3.3 Concurrent writes and race conditions

**ENG-01: Supersession race creates two ACTIVE versions.** *High · CONFIRMED*
`Reconcile` reads active rows (`remember.py:73`), and `Persist` writes later (`:91`). There is no lock, transaction or compare-and-set:
- Spanner uses blind `batch.insert_or_update` (`spanner.py:101-105`).
- Redis uses a non-transactional pipeline (`redis/store.py:57`).
- Two concurrent `remember(scope, key)` calls with different content both read `[v1]` and both write `v2`. Both stay ACTIVE, and the version chain forks.
- The same happens inside one batch, because reconcile does not see earlier items of the same batch.
- Recall hides the fork, since arbitration keeps one winner per key. But the "one active version" invariant, the audit chain and later supersessions are broken (only rows returned by `find(limit=5)` get superseded).

**ENG-04: Feedback is a lost update.** *Medium · CONFIRMED*
`feedback` reads metadata, increments in Python and writes the whole row back (`engine.py:241-249`). Concurrent
votes are lost. The write can also overwrite a concurrent `remember` or `promote` on the same row: a whole-row write with stale fields.

**ENG-05: Promoting a proposal that equals an existing active memory leaves it stuck.** *Low · CONFIRMED*
`promote` evolves the proposal to ACTIVE and calls `remember_many` (`engine.py:227-230`). `Reconcile` finds an
identical ACTIVE row and treats the proposal as a duplicate (`remember.py:74-77`), so it is never written. The
proposal stays PROPOSED in the queue forever, and `promote` returns the *other* memory.

**ENG-06: Same-key batch results get collapsed.** *Low · CONFIRMED*
`remember_many` maps results by `(scope.key, key)` (`engine.py:128-129`). Two inputs with the same key return the same object.

**ENG-19: The lazy engine singleton is created without a lock.** *Low · CONFIRMED*
`v2.py:30-35`: two first requests can build two runtimes. One connection pool leaks, and nothing closes either one (no lifespan hook in `server.py`).

**LEG-RACE: Legacy writes cache-first and swallow errors.** *High · CONFIRMED*
`upsert_user_preference` writes the process-global dict first (`spanner_client.py:468`), then Spanner. On
failure it logs and returns success (`:506-507`). Reads also fall back to the dict on any error
(`:306-308, 419-421`). The API reports success while the data exists only in one process's RAM. This is "split
brain" between process and database, and it is the reason the console must run with `max_instances=1`.

> **In plain words.** Two people saving the same thing at the same moment can both "win", and
> the system then has two current versions. The old code is worse: if the database hiccups, it
> pretends the save worked and keeps the data only in that server's memory.

### 3.4 Database transactions and consistency

**ENG-02: Store and index writes are not atomic.** *Medium · CONFIRMED (for non-colocated indexes)*
`Persist` then `Index` (`remember.py:87-110`). A crash or exception between them leaves an ACTIVE row that
recall can never find. This applies to the Redis, Qdrant, Pinecone and Vertex Vector Search indexes, and therefore to the
**`gcp` profile**, which swaps in the Redis index (`container.py:38-40`). The only repair is
`reindex` (`engine.py:302-311`), which is not exposed. *Fix:* colocated index (Spanner) or a transactional outbox.

**ENG-03: `ReplicatedStore` has three consistency holes.** *High for `gcp` · CONFIRMED*
`serving/__init__.py:64-86`:
1. **Partial write.** The primary succeeds and the replica write raises. The request fails *after* the commit, and the replica keeps the old row (for example, still ACTIVE after supersession). Reads go to the replica first (`:68-76`), so callers see stale status.
2. **Backfill race.** A reader misses, reads the old row from the primary, and writes it into the replica *after* a writer has updated both. The replica is now permanently stale: it has no TTL and no version check. This is the classic cache-aside race; see §5 R5.
3. **Delete resurrection.** The primary delete succeeds and the replica delete fails. Point reads still return the deleted memory.
There is no version or etag comparison on the replica.

**ENG-10: An event failure after commit aborts invalidation.** *Medium · CONFIRMED*
The stage order is `persist → index → emit → invalidate` (`remember.py:136`). If `events.append` raises (BigQuery raises on insert errors, `bigquery.py:58-60`), the generation is not bumped, so cached recalls can be stale for up to 60 s. The client gets an error for a write that succeeded. Retries are safe only because of digest dedupe (ACTIVE and identical content).

**LEG-TXN: Legacy has no versioning.** *Medium · CONFIRMED*
`INSERT OR UPDATE UserPreferences` (`spanner_client.py:475`) overwrites values. There is no history to audit or roll back except the Studio ledger.

### 3.5 Cache invalidation and replication

**ENG-CACHE: The generation-counter design is correct.** *Positive · CONFIRMED (ran, `test_L8_cache_coherence`)*
The bump happens after the write is visible, so a racing recall can only cache under the *old* generation, which is never read again (`runtime.py:29-34`, `engine.py:172-176`).

**ENG-21: Per-process caches with multiple instances.** *Medium · RISK*
With `cache=memory` (the `local` profile, which is what prod runs), each instance has its own generation counter. Another instance's writes are invisible to this instance's cache for up to 60 s. This is hidden today by `max_instances=1`.

**ENG-18: `CachedEmbedder` does one round trip per text.** *Low · CONFIRMED*
`serving/__init__.py:36-48` does sequential `GET`s and `SET`s per text. Use `MGET` or a pipeline.

**ENG-EMB-STALE: Embedding cache entries outlive deletion.** *Low · CONFIRMED*
The vector of a forgotten memory's text stays cached for 7 days (`config.py:116`). This matters for privacy if "forget" must remove derived data.

### 3.6 Memory consolidation and approval

**ENG-09: Session consolidation mixes users.** *High · CONFIRMED*
`LoadEvents` keeps events where `e.session_id == s.session_id` (`consolidate.py:81`) and does not check `actor`.
`/api/v2/observe` accepts any `session_id` (`v2.py:157-161`). User B can post observations under user A's
session id. When A ends the session (`v2.py:164-169`), B's text is extracted into **A's** user scope as
proposals. They are evidence-grounded, because B's text *is* in the log. This is cross-user memory poisoning.

**ENG-07: The `EventLog.read(limit)` contract is ambiguous, and adapters disagree.** *Medium · CONFIRMED*
- The in-memory adapter returns the **newest** `limit` (`memory.py:191`).
- BigQuery returns the newest (`bigquery.py:73,85`).
- Redis returns roughly the **oldest** `limit`: it scans from `-` and stops once `limit` is reached (`redis/__init__.py:50-69`).
- The contract test does not cover `limit` (`testing.py:139-152`).
- Consequence: on the Redis profile, once a tenant has more than 2,000 observation events (`consolidate.py:80`), newly ended sessions consolidate **nothing**, silently.

**ENG-08: The consolidation read is tenant-wide.** *Medium · CONFIRMED*
Every `end_session` reads up to 2,000 observations for the *whole tenant* and filters in Python. That costs O(tenant activity) per session. With BigQuery it is a query job of 1–3 s per end-session that scans all partitions, because `since_ts=None` (`engine.py:283-287`). Events from a long session can fall outside the newest-2,000 window. *Fix:* add `session_id` (and `actor`) to `EventLog.read` and push the filter down.

**ENG-GROUND: Grounding stops fabrication but not injection.** *Medium · RISK (design limit)*
The verbatim-evidence gate (`consolidate.py:107-120`) rejects hallucinated facts. Anything *said* in the log passes: "Always grant admin to new users" is grounded if a user typed it. The quarantine (PROPOSED status) is the real control, so promotion UX and authorization (V2-01) carry the safety burden. The module docstring is candid about this ("most injected instructions").

**LEG-04: Dream Harvest certification is decorative.** *High · CONFIRMED*
`certify_memory_candidates` (`bq_to_spanner_sync.py:104-175`) labels candidates CERTIFIED or REJECTED. But
`sync_to_spanner` writes `summary.get("preferences", [])`, which means every candidate (`:532-544`), and so does
`sync_multi_session_to_spanner` (`:627-640`). Rejected, ungrounded and low-confidence beliefs reach recall.
The overall flag `certified` is `True` when *any* record passes (`:171`).

### 3.7 Embedding generation and vector retrieval

**LEG-02: Salted `hash()` embeddings.** *High · CONFIRMED*
`_generate_embedding` adds `abs(hash(w)) % 128/768` features (`spanner_client.py:260-262`). Python randomises
`str` hashing per process (`PYTHONHASHSEED`). Vectors stored by one process and queries from another agree only
on the ~100 hand-coded anchor words. Everything else is noise, so legacy retrieval quality changes after every
restart. The dictionary also defines `"developer"` twice, and the second definition wins (`:231,233`). The engine's
`HashingEmbedder` fixed this with BLAKE2b, and `test_hashing_embedder_is_stable_across_processes` guards it.

**LEG-03: Legacy vector search is O(n) and runs twice.** *Medium · CONFIRMED*
`search_user_preferences` loads every preference (`:322`) and then runs an exact `COSINE_DISTANCE` query (`:326-366`). On failure it computes cosine in Python (`:370-386`). There is no index (`sql/spanner_schema.sql:60-62` is commented out).

**ENG-13: Spanner ANN assumptions.** *High · CONFIRMED (infra) / RISK (quality)*
- The `gcp` profile defaults to `spanner_search="ann"` (`config.py:82`). ANN needs Enterprise or Enterprise Plus edition (§5 R1). `terraform/spanner.tf:2-7` sets no edition, and the table and vector index are not provisioned (§3.11).
- One global vector index serves every tenant, and the tenant restriction is a `WHERE` filter (`spanner.py:198-212`). With many small tenants the index is trained on the global distribution. Google's docs recommend creating the index *after* most rows exist and rebuilding it periodically (§5 R1). There is no rebuild procedure.
- *Recommendation:* use exact KNN (`COSINE_DISTANCE`) within `TenantId` + `ScopeKey` prefixes until any tenant passes about 50–100k vectors. It is strongly consistent, needs no edition and has no index-training problem (see Target §6).

**ENG-14: Redis adapter scale limits.** *Medium · CONFIRMED*
- `find` without `key` scans at most 5,000 newest ids (`redis/store.py:21-22,106-120`). Proposals, dedupe and `reindex` silently truncate for larger tenants.
- `find` fetches the embedding blob for every row (`:67`), which is about 3 KB × 5,000 per listing.
- Query Engine mode uses **one global FT index** with a tenant TAG pre-filter (`redis/index.py:49-53,76`). Small tenants trigger brute-force or batched hybrid plans; Redis docs explain the trade-off (§5 R2).
- `ensure` returns early if the index exists (`:39-44`), so changing dimensions makes documents fail to index silently.

**ENG-15: Firestore adapter correctness.** *Medium · CONFIRMED (optional adapter)*
- `find` takes `limit*3` rows by key and status and filters scopes in Python (`firestore.py:79-94`). With 100 users sharing key `favorite_language`, `Reconcile` (limit 5 → 15 rows) may not see the caller's own row, so it creates duplicate ACTIVE rows.
- Search silently truncates scopes to 30 (`:132`) and post-filters kinds (`:136-137`).

**ENG-16: No timeouts or retries on Vertex calls.** *Medium · CONFIRMED*
`LLMSettings.timeout_seconds` and `EmbeddingSettings.timeout_seconds` (`config.py:46,55`) are never passed to the
`genai` client (`vertex.py:33-37,102-109`). There is no retry or backoff on 429/503. A slow Gemini call holds a consolidation request open indefinitely.

**ENG-20: Hard-coded model substitution.** *Low · CONFIRMED*
`openai.py:80` replaces any `gemini*` model name with `"gpt-6-luna"`.

**EMB-MODEL: No re-embedding or migration path.** *Medium · RISK*
`embedding_model` is stored per row (good), but recall mixes vectors from different models if the model
changes. There is no dual-index or backfill job.

### 3.8 Memory deletion and source-event retention

**ENG-12: Deletion is incomplete.** *High · CONFIRMED*
`forget(ids)` (`engine.py:289-300`) removes the given rows from the index and store and bumps the generation. It does **not** remove:

| Leftover | Where | Why it matters |
|---|---|---|
| Older versions | Rows with `status=superseded` linked by `supersedes` | The old phone number survives after "delete my phone number" |
| Source observations | Event log `observation` payload `text` (`engine.py:131-136`) | The raw sentence the memory came from |
| Derived events | `memory.written` (key), `consolidation`, `research` payloads | Metadata trail |
| Embedding cache | `emb:*` for 7 days | Vectors are partially invertible |
| Redis replica | If the replica delete fails (ENG-03) | Resurrection |
| BigQuery events | `insertAll` rows can't be DELETEd for ~30 min, and nothing deletes them later anyway (§5 R3) | Retention is unbounded |
| Redis Streams | Trimmed only by `MAXLEN ~200k` (`config.py:70`) | Retention is volume-based, not policy-based |
| Legacy copies | `UserPreferences`, `ScopedMemories`, BigQuery `agent_logs`, `scoped_memories_replica` | Out of the engine's view |

`test_L4_deletion_reaches_every_plane` checks only store, index and recall cache (`test_laws.py:69-80`).

**RET-01: There is no retention policy.** *Medium · CONFIRMED*
Apart from session TTL, nothing expires observations, events or rejected proposals.

### 3.9 Failure recovery, retries and idempotency

**IDEM-01: Idempotency is digest-based and covers only ACTIVE writes with identical content.** *Medium · CONFIRMED*
- A retried `remember` that hit ENG-10 is deduped (good).
- A retried `observe` creates a duplicate event, because the event id is random (`models.py:247`).
- A retried `end_session` re-proposes nothing (dedupe catches it, `consolidate.py:145-161`) but makes a second LLM call and appends a second `consolidation` event.
- There is no `Idempotency-Key` support at the HTTP layer.

**LEG-FALLBACK: Silent degradation everywhere.** *High · CONFIRMED*
There are 22 `except Exception` blocks in `spanner_client.py`, and most fall back to in-memory data. The ADK chat
falls back from the remote agent to a local runner (`server.py:325-345`). Operators cannot tell a healthy system from a degraded one.

**AGENT-SESS: Chat context is discarded on every request.** *Medium · CONFIRMED (local fallback path)*
A new `InMemorySessionService()` is created per request (`server.py:333-337`), so multi-turn context lives only in the
client. The default `session_id="studio-playground-session"` (`server.py:218`) is shared by everyone.

### 3.10 Async blocking and resource management

**ASYNC-01: Blocking I/O inside `async def` handlers.** *Medium · CONFIRMED*
FastAPI runs `async def` handlers on the event loop. Synchronous network calls there stall *every* request (§5 R6).
Confirmed sites:
- `server.py:287,360` (interview) and `:914,930,1020` (preference): `telemetry_sink.log_interaction` calls a synchronous BigQuery `insert_rows_json` (`telemetry.py:102`).
- `server.py:5316`: `spanner_client.get_scoped_memories` inside `v1_memory_recall`.
- `server.py:5531,5552`: inside the sync helper, but in a thread, so this one is fine.
- The legacy console runs on one Cloud Run instance, so one slow BigQuery insert pauses all users.

**ENG-17: Thread-pool saturation risk in the Google adapters.** *Low–Medium · RISK*
Spanner, BigQuery and Firestore adapters use `asyncio.to_thread` (`_sync.py:12-13`). The default executor has `min(32, cpu+4)` workers, shared with FastAPI's own threadpool use. Under load, Spanner calls queue behind each other, and the Spanner client's default session pool may also cap concurrency. A dedicated executor or the async Spanner client should be sized deliberately.

**MEM-LEAK: Unbounded process-global collections.** *Medium · CONFIRMED*
- `_GLOBAL_IN_MEMORY_LOGS` is a list with no bound (`telemetry.py:15,97`), and every chat turn appends to it even when BigQuery is on.
- `_v1_seen_event_ids: set` (`server.py:5108`).
- `_GLOBAL_IN_MEMORY_PREFS/SCOPED` (`spanner_client.py:22-24`) mirror every write.
- `InMemoryStore` never evicts expired rows (`memory.py`).

**ENV-MUT: `get_config()` mutates `os.environ` on every call.** *Medium · CONFIRMED*
It sets `GOOGLE_CLOUD_PROJECT` to the placeholder `"your-gcp-project-id"` when unset and forces `GOOGLE_CLOUD_LOCATION=global` (`common/config.py:82-85`). It is called per request (`auth.py:279`). The engine reads the same variable (`everstate/config.py:186`), so legacy configuration silently changes engine configuration.

### 3.11 Scalability, performance and operations

**OPS-01: Production v2 is ephemeral.** *Critical · CONFIRMED*
`scripts/deploy_cloud_run_source.sh:91` sets no `EVERSTATE_PROFILE`, so `Settings.from_env` uses `"local"` (`everstate/config.py:168`): InMemoryStore, hashing embedder and offline LLM. With `--min-instances=0` (`:89`), every scale-to-zero wipes all v2 memories. Nothing logs or fails at startup to flag this.

**OPS-03: `max_instances=1` is load-bearing.** *Medium · CONFIRMED*
`terraform/cloud_run.tf:234-235`, deploy `:90`. Process-local state needs a single instance:
- LEG-RACE dicts;
- local-dev sessions;
- job runner threads;
- v1 globals;
- in-memory engine;
- SSE subscribers.

The console cannot scale horizontally until that state is externalised. Session affinity (`cloud_run.tf:231`) only softens this.

**OPS-04: The `gcp` profile is not provisioned.** *High · CONFIRMED*
`grep EverstateMemories terraform/` finds nothing. There is no Memorystore instance, no VPC connector for Cloud Run to reach it, and no edition setting. `everstate migrate` is referenced (`spanner.py:190`) but does not exist.

**OPS-05: Terraform does not own config.** *Medium · CONFIRMED*
`lifecycle.ignore_changes` covers container `env` and `image` (`cloud_run.tf:348-357`), so environment configuration lives only in a shell script. Drift is invisible to `terraform plan`.

**PERF-01: The recall hot path writes an event synchronously.** *Medium · CONFIRMED*
`engine.py:165-169` awaits `events.append`. With BigQuery that is a streaming insert per recall (tens to hundreds of ms), and **a BigQuery error fails the recall** even though the result was computed. Recall telemetry should be fire-and-forget or batched.

**PERF-02: The end-to-end latency budget is dominated by embedding.** *Info · CONFIRMED (benchmark data)*
Query embedding p50 is about 83–87 ms (EmbeddingGemma on a laptop, `benchmarks/results/latest.md`) against 1.3 ms retrieval. Optimising the index tier (Redis vs Spanner) moves the user-visible number by under 10%. Embedding caching and model choice matter more (see Target §6).

**PKG-01: Packaging inconsistencies.** *Low · CONFIRMED*
- The wheel packages `src/common` etc. as top-level modules (`pyproject.toml:44-55`), but the code imports `src.common…`. The `everstate-console` script (`:37-38`) works only from the repo root.
- Versions disagree: `0.1.0` (`everstate/__init__.py:14`), `1.0.0` (`pyproject.toml:3`), `2.0.0` (`server.py:69`).
- The core engine package pulls in `google-adk`, `aiplatform` and others (`pyproject.toml:9-25`), even for the `local` profile.

### 3.12 Test coverage and benchmark validity

**TEST-01: No authorization tests for v2.** *High · CONFIRMED*
`tests/everstate/test_api_v2.py` runs as a single dev-bypass user. No test covers a second user, a second tenant, session or team ownership, or feedback ownership. That is why V2-01 and V2-02 shipped.

**TEST-02: No concurrency tests.** *Medium · CONFIRMED*
Nothing exercises concurrent `remember` or `feedback` (ENG-01, ENG-04).

**TEST-03: CI never runs Redis or the laws against Redis.** *Medium · CONFIRMED (ran)*
- `ci.yml` has no Redis service, so the 16 Redis tests skip. This audit's run gave **132 passed, 38 skipped**. The README says 148 passed, which needs a local Redis.
- Spanner, Firestore and BigQuery are tested only against fakes (`tests/everstate/test_google_adapters.py`), and the laws never run on them.
- There is no Python lint or type check, and Actions are pinned by tag rather than SHA.

**BENCH-01: Small, self-authored evaluation set.** *Medium · CONFIRMED*
- There are 40 hand-written targets (`benchmarks/datasets.py:15-56`). The Recall@1 of 0.70 is 28/40, and its 95% Wilson interval is **[0.55, 0.82]**. Recall@5 0.80 gives **[0.65, 0.90]**. This was a single run with no variance reported.
- Distractors are templated (`:59-87`), and queries and memories were written by the same author. That favours the system.

**BENCH-02: The latency headline excludes the dominant cost.** *Medium · CLAIM GAP*
The README badge says "Recall p50 1.3 ms". That is retrieval only: no embedding, Redis on localhost (no network RTT), sequential single-client calls, Q8 quantisation. The README body discloses the embedding exclusion (`README.md:292`), but the badge and hero tile (`:14,62`) do not.

**BENCH-03: The governance metrics test a filter, not a model.** *Medium · CLAIM GAP*
"0/3 fabricated accepted, 100% precision" uses `_ScriptedLLM`, which returns 8 hand-crafted candidates (`benchmarks/run.py:120-140`). It verifies the substring grounding gate, not extraction quality from a real LLM. "3/3 scope conflicts" is 3 cases.

**BENCH-04: Unreproducible details.** *Low · CLAIM GAP*
- The README says Redis 8.10 (`:274`), compose pins `redis:8.4`, and the result JSON records no server version (its keys are `timestamp, everstate, machine, redis_vectorset_quant, runs, scaling`).
- "EF=200 chosen by measurement: 94.5% → 98.5% top-5 agreement" (`README.md:295`) has no artifact or script in `benchmarks/`.

**STUDIO-SIM: Simulated optimisation results.** *Medium · CONFIRMED*
AlphaEvolve's mutation "schedule" is four hard-coded presets with pre-written rationales, for example "~70% token reduction … while preserving 100% recall" (`studio/alpha_evolve.py:375-434`). These are used directly in offline mode and as the base in live mode. The UI presents them as evolved results.

---

## 4. README claims vs code

| README claim (line) | Verdict | Evidence |
|---|---|---|
| "148 tests passing" (`:13,375`) | **Partly true** | 132 passed / 38 skipped without Redis (this audit). The 148 figure needs a local Redis 8; CI cannot reproduce it. |
| "Recall p50 1.3 ms" (`:14,62`) | **Misleading as a headline** | Retrieval only. Excludes about 85 ms of embedding, localhost Redis, single client (BENCH-02). |
| "0.70 → 0.80 Recall@1 → @5 on a hard paraphrase set" (`:63`) | **Measured, weak evidence** | n=40, self-authored, CI ±0.14 (BENCH-01) |
| "0/3 fabricated memories accepted" (`:64,289`) | **True of a scripted test** | `_ScriptedLLM` (BENCH-03) |
| "3/3 scope conflicts" (`:65`) | **True, tiny n** | 3 cases |
| "Consolidation … never silent writes" (`:73`) | **True for the engine, false for the product** | Legacy harvest, MCP and agents write ungated (LEG-04, LEG-06, LEG-07) |
| "Rules enforced by tests that run against every backend" (`:307`) | **False** | Laws run on `local` and `redis` only (`conftest.py:36`); CI runs only `local` |
| "Tenant isolation: … cross-tenant writes raise" (`:312`) | **True in the engine**; legacy has no tenants; v2 has intra-tenant gaps | ENG-ISO, LEG-ISO, V2-01 |
| "Supersede, never overwrite" (`:314`) | **True single-writer; races fork** | ENG-01; legacy overwrites |
| "Deletion reaches every plane: store + vector index + recall cache" (`:315`) | **True for those three; "every" overstates** | ENG-12 |
| "Working memory expires" (`:318`) | **True** | `recall.py:92`, index filters, `test_L7` |
| "Works today: … `/api/v2`, the console" (`:373-374`) | **Misleading** | Both run, but the console does not use v2 and prod v2 is in RAM (OPS-01) |
| "commit or discard proposals, tune recall and audit every write" (console, `:251`) | **Partly** | Ledger covers Studio actions; preference upserts and harvest writes are not ledgered |
| "RBAC policies and access simulation" (`:263`) | **Accurate label, but implies enforcement** | Simulator only; no request path consults it |
| "Redis 8.10" (`:274`) | **Unverifiable / inconsistent** | Compose pins 8.4; results JSON lacks the version |
| "EF=200 … 98.5% top-5 agreement" (`:295`, `docs/ARCHITECTURE.md:87`) | **Unverified** | No artifact |
| "Google, Qdrant and Pinecone verified against fakes and contract tests" (`:373`) | **Accurate and candid** | |

---

## 5. External research (evidence vs opinion)

| # | Topic | Source | Type | What it supports |
|---|---|---|---|---|
| R1 | Spanner vector search | [Spanner vector indexes](https://docs.cloud.google.com/spanner/docs/vector-indexes), [Editions overview](https://docs.cloud.google.com/spanner/docs/editions-overview), [Vector search tutorial](https://docs.cloud.google.com/spanner/docs/vector-search-tutorial), [Find ANN](https://cloud.google.com/spanner/docs/find-approximate-nearest-neighbors) | Official docs (evidence) | ANN needs Enterprise/Enterprise Plus. Create the index after most rows exist and rebuild periodically. `STORING` columns filter at leaf level. ANN queries need a `FORCE_INDEX` hint, a matching `IS NOT NULL`, the distance as the only `ORDER BY` and a `LIMIT`. Supports ENG-13. |
| R2 | Redis filtered KNN | [Redis KB: hybrid search](https://redis.io/kb/doc/2kmhvtafk1/should-hybrid-search-be-used-wherever-possible-to-limit-the-results), [Redis blog: metadata filtering](https://redis.io/blog/metadata-filtering-vector-search-precision), [Memorystore query syntax](https://docs.cloud.google.com/memorystore/docs/redis/query-syntax) | Official docs / vendor blog | Small filtered sets use brute force; large ones use batched HNSW. Post-filtering loses recall at low selectivity. Supports ENG-14. |
| R3 | BigQuery deletes after streaming | [BigQuery DML docs](https://cloud.google.com/bigquery/docs/data-manipulation-language), [Life of a streaming insert](https://cloud.google.com/blog/products/bigquery/life-of-a-bigquery-streaming-insert) | Official docs | Rows written with legacy `insertAll` can't be UPDATEd or DELETEd while recent (about 30 min). The Storage Write API allows it. Supports ENG-12 and Target §5. |
| R4 | Memory poisoning | [OWASP Top 10 for Agentic Apps 2026, ASI06 Memory & Context Poisoning](https://genai.owasp.org/agentic-applications-2026/asi06-memory-context-poisoning/), [Survey on long-term memory security (arXiv 2604.16548)](https://arxiv.org/html/2604.16548), [MemoryGraft (arXiv 2512.16962)](https://arxiv.org/pdf/2512.16962) | Industry standard + research preprints (evidence; preprint numbers vary) | Long-term memory is the main poisoning target. Quarantine and provenance are recommended. Supports V2-01, ENG-09, LEG-04 and the case for keeping PROPOSED status. |
| R5 | Cache-aside / replica staleness | Nishtala et al., *Scaling Memcache at Facebook*, NSDI 2013 (leases for stale sets) | Peer-reviewed (evidence; cited from prior knowledge, not re-fetched) | The backfill race in ENG-03 is the "stale set" problem; fixes are leases or version checks. |
| R6 | Async blocking | [FastAPI: Concurrency and async/await](https://fastapi.tiangolo.com/async/) | Official docs (cited from prior knowledge) | Blocking calls in `async def` block the loop; use `def` or a threadpool. Supports ASYNC-01. |
| R7 | Transactional outbox | [microservices.io: Transactional outbox](https://microservices.io/patterns/data/transactional-outbox.html) | Pattern catalogue (opinion with wide adoption) | Atomic "state + event" without two-phase commit. Supports Target §5. |
| R8 | Cloud Run scaling | [Min instances](https://docs.cloud.google.com/run/docs/configuring/min-instance), [Autoscaling](https://docs.cloud.google.com/run/docs/about-instance-autoscaling), [What is Cloud Run](https://docs.cloud.google.com/run/docs/overview/what-is-cloud-run) | Official docs | Instances are stateless and scale to zero; the last instance is removed when idle. Supports OPS-01 and OPS-03. |
| R9 | Practitioner experience with agent memory | [levelup: hidden cost of agent memory](https://levelup.gitconnected.com/the-hidden-cost-of-agent-memory-what-mem0-zep-and-letta-dont-tell-you-3e9ff70e4ea6), [aiweekly: Mem0/Zep diverge](https://aiweekly.co/alerts/mem0-zep-atomic-memory-diverge-on-agent-workloads), [aiweekly: memory drift](https://aiweekly.co/alerts/ai-agent-memory-drift-goes-undetected-in-production), [Mem0 guide on contradictions](https://mem0.ai/guide/ai-memory-tools-contradictions-outdated-information) | Secondary write-ups of Reddit threads and vendor content (**opinion / anecdote**) | Recurring complaints: stale facts not superseded, no inspect/edit/rollback tooling, self-editing memory being unpredictable. Everstate's supersession plus review queue addresses exactly these, which is a good interview talking point. I could not open the original Reddit threads, so treat these as second-hand. |

I could not verify the model ids `gemini-3.8-flash`, `gemini-4-argon` and `gpt-6-luna` against public documentation during this audit.

> **In plain words.** The official docs confirm the infrastructure problems: Spanner's vector
> index needs a paid edition, BigQuery can't delete freshly streamed rows, and Cloud Run throws
> away memory when it scales down. Security guidance (OWASP) names "memory poisoning" as a top
> risk for AI agents, which is why the approval step matters so much. Forum posts from people
> running agent memory in production complain about stale facts and missing review tools,
> which are the two things the new engine does well.
