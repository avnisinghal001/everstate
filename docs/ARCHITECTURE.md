# Everstate architecture

One package (`src/everstate`), one service, one memory engine. Every client goes through the
same authorization layer and the same pipelines.

```mermaid
flowchart TB
  subgraph Clients
    UI[Dashboard<br/>web/]
    REST[REST clients]
    MCP[MCP coding agents<br/>python -m everstate.mcp]
    ADK[ADK agents<br/>everstate.integrations.adk]
  end
  subgraph Service["everstate.api (FastAPI, stateless)"]
    AUTH[authenticate<br/>Firebase cookie / ID token · OIDC · IAP · API key]
    ROUTES["/api/v2 routes"]
  end
  SVC[MemoryService<br/>identity-bound use cases]
  POL[policy.authorize<br/>pure, table-tested]
  ENG[Everstate engine<br/>remember · recall · consolidate · promote · forget]
  PORTS{{"Ports: MemoryStore · VectorIndex · EventLog · Directory · Cache · Embedder · LLM · Researcher"}}
  UI & REST --> AUTH --> ROUTES --> SVC
  MCP -->|HTTP + API key| AUTH
  ADK --> SVC
  SVC --> POL
  SVC --> ENG --> PORTS
  PORTS --> L[(local: in-process)]
  PORTS --> R[(redis: Redis 8 / Memorystore)]
  PORTS --> G[(gcp: Spanner + Vertex AI, Redis cache)]
```

## Layers

| Layer | Module | Knows about | Never imports |
|---|---|---|---|
| Domain | `everstate.domain` | memories, scopes, events, the versioning rule, directory records | anything with I/O |
| Ports | `everstate.ports` | the contracts adapters implement | SDKs |
| Pipelines | `everstate.pipeline` | remember / recall / consolidate stages | SDKs, HTTP |
| Engine | `everstate.engine` | tenant boundaries and the memory lifecycle | who the caller is |
| Policy | `everstate.policy` | who may do what to which scope | I/O |
| Service | `everstate.service` | the authenticated principal, directory facts, use cases | HTTP |
| Driving adapters | `everstate.api`, `everstate.mcp`, `everstate.integrations`, `everstate.cli` | frameworks | adapters' internals |
| Driven adapters | `everstate.adapters` | one backend each | the engine |

`tests/everstate/test_architecture.py` enforces the dependency direction with an AST scan:
only edge packages import SDKs or frameworks, and the core never imports a driving adapter.

## Identity, tenancy and authorization

- **Authentication** (`api/auth.py`) yields a verified email. Identity headers on their own are
  never trusted. Blocking verification (certificate fetches, account lookups) runs in a worker thread.
- **Tenant** (`policy.resolve_tenant`): a domain listed in `EVERSTATE_ORG_DOMAINS` forms a shared tenant.
  Every other email is its own **personal tenant**. Consumer domains therefore never share data.
- **Admins**: `EVERSTATE_ADMINS` administer their organisation; a personal tenant's owner administers it.
- **Teams and agents** are records in the `Directory` port: team members and admins, and each agent's owner.
  - **Deleting a team or agent retires its id.** The record becomes a tombstone that grants nothing, and creating the same
    id again is refused (409). Memories are keyed by `team:<id>` / `agent:<id>`, so a reused id would hand the old memories
    to whoever recreated it.
  - The memories themselves are kept: deleting a record never deletes data. Tenant admins can still review or delete them.
  - Create, delete and reuse all go through one atomic `Directory.update` of the same document, so no interleaving reattaches data.
- **Session ids** are namespaced on the server as `<email>/<client id>`. A caller cannot name
  another user's session.
- **`policy.authorize(principal, action, scope, facts)`** is the only decision point:

| scope | read / feedback | write | review (approve / reject) | delete |
|---|---|---|---|---|
| `user:<self>` | yes | ACTIVE | yes | yes |
| `session:<self>/…` | yes | ACTIVE, expires | yes | yes |
| `team:<t>` | members (+ tenant admins) | members → PROPOSED | team admins, tenant admins | team admins, tenant admins |
| `agent:<a>` | owner, tenant admins | owner → PROPOSED | owner, tenant admins | owner, tenant admins |
| `org:<tenant>` | every member | PROPOSED | tenant admins | tenant admins |
| anything else | no | no | no | no |

Writes to shared scopes are quarantined for everyone, admins included, so a shared memory always
has an attributable approval. Agent tools (MCP, ADK) write with `review=True`, so even
personal memories they write wait for the person (OWASP ASI06, memory poisoning).

## Write path: atomic supersession

```
remember: normalize → embed → persist → index → invalidate → emit
```

`persist` calls `MemoryStore.write_versioned(memory)` once per memory. Inside one atomic unit,
the store reads the ACTIVE rows for `(tenant, scope, key)` and applies
`domain/versioning.py:plan_versioned_write`:

- a new write whose id is already stored → no-op that returns the stored row (create-once; same id with
  different content raises `Conflict`). Imports derive proposal ids from their content to get this;
- identical content to the ACTIVE row → no-op (dedupe);
- otherwise the ACTIVE row becomes SUPERSEDED and the new row is version n+1 with `supersedes`;
- `expect=PROPOSED` (promotion) must still find a PROPOSED row, so double promotion raises `Conflict`.

| Backend | Atomic unit |
|---|---|
| in-process | one `asyncio.Lock` |
| Redis | `WATCH` the per-(scope, key) active set and the rows read, then `MULTI/EXEC`, retrying on `WatchError` with jitter |
| Spanner | one read-write transaction; reads lock the scanned key range, and the client retries `ABORTED` |
| SQLite (example) | `BEGIN IMMEDIATE` transaction |

Writes for different `(scope, key)` slots in one batch run concurrently, capped at 16. Writes to
the same slot keep input order. Feedback and rejection use `MemoryStore.update_many`, an atomic
read-modify-write, so concurrent votes are never lost.

**Index consistency.** On Spanner the vector lives in the row and is committed in the same
transaction. Elsewhere the index is updated after the store commits, with retries. If it still
fails, the failure is recorded as an `index.repair_needed` event, and `reindex` (CLI or admin
endpoint) rebuilds the index from the store. Recall re-checks every hit against the store, so
a stale index can hide a memory but can never return a superseded, deleted, expired or
out-of-scope one.

**Cache coherence.** Each write replaces the tenant's random *generation token*, which is part
of every recall-cache key. The key also fingerprints the recall rules in force (effective relevance floor, scoring
weights, candidate pool), so raising the floor, or another instance configured differently on the same cache,
never serves an entry computed under other rules. Invalidation therefore costs O(1), and a lost or evicted token can
never resurrect old entries. The cache is wrapped in `SafeCache`: if Redis fails, reads become
misses and writes become no-ops. The bump is retried briefly, and failures are logged and
counted in `/api/v2/health` (`cache_invalidation_failures`).

Invalidation is an optimisation, not the safety mechanism. Every cache hit is re-validated with
one `get_many` on the store: each cached memory, both returned and *suppressed* (the explanation
carries their content), must still exist, be ACTIVE and unexpired, and have the same scope,
version and content. Otherwise the hit is discarded and recall recomputes.
An entry's TTL is also capped at its earliest-expiring memory. So even when invalidation fails,
the cache never serves a deleted, superseded or expired memory. What it *can* do is omit a memory
written since the entry was cached, for at most the TTL (60 s). The cost is one point read per
cache hit.

**Partial batch failure.** If one `(scope, key)` slot of a batch fails, the slots that committed
still go through `index`, `invalidate` and `emit` before the error is raised to the caller. A failed
`memory.written` audit append is logged and never turns a committed write into a reported failure.

**Imports are idempotent, also under concurrency.** `POST /api/v2/import` (`MemoryService.import_memories`):
- Each item is validated on its own and strictly: key, content, scope, scope id and kind must be strings,
  confidence a real number. An invalid or forbidden item is reported with its index in `errors`.
- Several items for one `(scope, key)` slot: the last one wins and the earlier ones are counted in
  `replaced_in_file`, so a file never writes intermediate versions. Items are validated first, so an invalid later
  item never displaces a valid earlier one. The dashboard sends items that could share a slot in the same
  25-item request, so a batched import gives the same result as a single request.
- Direct writes rely on the store's atomic dedupe: an identical ACTIVE memory makes the write a no-op (`unchanged`).
- Proposals get an id derived from `(tenant, scope, kind, key, content)`, and the create-once rule above writes
  each id at most once. Concurrent imports, on one instance or many, therefore queue a proposal once, and a
  proposal already promoted or rejected is not queued again.
- An infrastructure failure stops the request at that item (`stopped`). Everything before it is committed, so
  retrying the whole file imports only what is missing.

Transcript imports tag every turn with the import's content hash and position, and skip turns already stored.
The check-then-append runs under a short lease on `(session, import id)`, claimed through the atomic
`Directory.update`. A concurrent import of the same transcript gets `Conflict` (409) instead of interleaving,
and can be retried. Deleting a session removes its turns, so the same transcript can be imported into it again.

## Read path

```
recall: embed_query → vector_search (k × 4) → hydrate (store re-check) → score → arbitrate → top_k
score = 0.75·similarity + 0.15·2^(−age/30d) + 0.10·confidence + 0.20·(E[utility] − ½)
```

`E[utility]` is the Beta-posterior mean of helpful / unhelpful feedback, so it starts neutral.
Arbitration groups candidates by key:
- guardrails let the broadest scope win (ORG > TEAM > AGENT > USER > SESSION);
- everything else lets the narrowest scope win.

Losers come back as `suppressed`, with the reason.

**Relevance floor.** `score` drops every candidate whose cosine similarity is below a floor, so an
unanswerable question returns nothing instead of the k least-irrelevant memories. Similarity scales
differ widely between embedding models, so the floor is calibrated per model family
(`config.CALIBRATED_MIN_SIMILARITY`): it is the threshold that maximises Youden's J (relevant memories kept
plus unanswerable questions left empty) on the benchmark's calibration questions. For EmbeddingGemma it is
0.32. On a held-out set (another person and workplace, written separately) it keeps 56% of relevant memories,
including every direct one, and leaves 82–86% of unanswerable questions empty. The previous global 0.1 left 4% empty.

The gap is indirect questions, whose answer needs inference (a dinner question against a vegetarian preference).
Half of the held-out ones are missed. A relevance study (`docs/PROGRESS.md`) tried a recalibrated floor, a separate
floor for the best match, a cut relative to the best match, kind-specific floors, the memory key as the embedding
title, and another query prompt. Everything that cut irrelevant context also lost valid matches on the held-out
set, and nothing recovered indirect matches without flooding unrelated questions: 72–81% of unanswerable questions
have a best match above the 0.20 such answers score. Telling them apart needs a reasoning step (an LLM or
cross-encoder reranker), which is on the roadmap. Models without an entry
(Vertex `gemini-embedding-001`, OpenAI-compatible) keep the permissive 0.1 until someone calibrates
them with `python -m benchmarks.run --suites relevance`. `EVERSTATE_RECALL_MIN_SIMILARITY` overrides
the floor. The System page shows the effective floor and its source.

**Timings.** `latency_ms` covers the whole call up to the audit append. `trace.stages_ms` lists only work
done by that call. A computed recall reports `cache_lookup`, the six pipeline stages and `cache_store`.
A cache hit reports `cache_lookup` and `cache_validate` (the store re-check below), never the timings
of the computation that filled the entry.

On Spanner, `exact` mode runs `COSINE_DISTANCE` through the covering
`EverstateMemoriesByScope(TenantId, ScopeKey, Status) STORING (Kind, Embedding, …)` index.
Recall is always restricted to the caller's scopes (user, org, own teams and agents, session),
so the scan covers hundreds to low thousands of rows. ANN (`APPROX_COSINE_DISTANCE`, Enterprise
edition) is opt-in once a scope set grows past roughly 50k vectors.

## Consolidation

```
consolidate: load_events → extract (LLM, JSON schema) → ground → gate → dedupe → propose
```

- **Only the caller's own observations** in the requested sessions are read, filtered by actor and session.
- **Checkpoint and lease** (`domain/checkpoint.py`, stored through the atomic `Directory.update`).
  Each `(actor, session)` has a checkpoint document:
  - **Cursor:** events are ordered by `(ts, id)` on every adapter. The checkpoint keeps the highest
    processed timestamp plus the ids processed in the trailing 5 s window. A run re-reads from
    `cursor − 5 s` and drops those ids, so events sharing a timestamp across batch boundaries are
    neither skipped nor repeated. An event that arrives late with a timestamp up to 5 s older than
    the cursor (clock skew between replicas) is still processed once.
  - **Lease:** a run claims the checkpoint before reading. A concurrent run for the same session gets
    `Conflict` (HTTP 409) instead of proposing the same memories twice. The cursor advances only if
    the run still holds the lease after its proposals are stored. A crashed run's lease expires after
    `timeout × (retries + 1) + 60 s`.
  - **Failure:** any failure (an unparseable or schema-less model reply, a store error) releases the
    lease without advancing, so a retry sees the same events. Retrying after success makes no LLM
    call and creates no proposals.
- **Grounding.** The evidence quote must appear in **user-authored** events. Assistant turns are
  context, never evidence. Each proposal's provenance lists the specific events that contain its
  quote.
- The **gate** rejects candidates below the confidence threshold, and **dedupe** rejects anything
  already ACTIVE or PROPOSED in the target scope. Every rejection carries a reason.
- Model calls go through `ResilientLLM`: a timeout, plus jittered retries on transient errors only.

## Deletion and retention

`forget(ids)` deletes the memory and every older version of the same `(scope, key)` (found by
version number, so a chain broken by an earlier failure cannot orphan a version). It also deletes
the source events its provenance names and its cached embedding vectors, and bumps the generation.
Dependents go first and the requested rows last: events, cached vectors, index entries, older
versions, then the memory itself. If a step fails, the anchor row still exists, so retrying
`forget` with the same ids completes the deletion. Every step is idempotent.
It writes a `forget` event that holds only ids and key hashes, never content. The receipt
reports counts per plane: `store`, `index`, `versions`, `events`, `embedding_cache`, `recall_cache`.

The receipt never claims cleanup that did not happen. `incomplete` lists the planes that could not be confirmed:
- `recall_cache`: the generation bump failed, so the plane reports 0. Cached recalls are still re-validated, so the
  deleted memory is not served from cache.
- `embedding_cache`: the cache was unreachable, so the cached vectors expire with their TTL.

The memory itself, its versions, source events and index entries are gone in either case. The dashboard shows an
incomplete deletion as a warning.

`forget_session` removes a session's turns, its working memory and its consolidation checkpoint.

Retention:
- Observations expire after `EVERSTATE_RETENTION_OBSERVATION_DAYS` (default 30). Spanner and
  in-process enforce this by row TTL / filter; Redis filters at read and trims by stream length.
- Session-scope memories expire after 24 h.

## Profiles

| Profile | store / index / events / directory | cache | embedder / llm | Durable |
|---|---|---|---|---|
| `local` | in-process | in-process | hashing / offline rules | no |
| `redis` | Redis 8 (Query Engine or Vector Sets, Streams, hashes) | Redis | any | as configured in Redis |
| `gcp` | Spanner (exact KNN in-row, events, directory) | Redis or `none` | Vertex AI / Gemini | yes |

`Settings.check_deployable()` refuses to start on Cloud Run (`K_SERVICE` set) with any in-process
or stand-in adapter unless `EVERSTATE_ALLOW_EPHEMERAL=true`. This prevents production silently
running the in-memory profile, which is what happened before (audit OPS-01).

Operators get each of those reasons reported separately, because they mean different things:
- **Non-durable:** an in-memory store, index, events or directory (`non_durable_ports()`). Data is lost on restart.
- **Process-local:** an in-memory cache. It holds no data.
- **Stand-in:** the offline LLM or the hashing embedder (`stand_in_ports()`). Output quality is affected, data is not.

On Redis, the store's health probe also reports the server's persistence settings (`persistence.durable`:
AOF or RDB `save` schedule; `null` where `CONFIG` is blocked, as on Memorystore). The System page warns
about data loss only for a non-durable port or a Redis with persistence off.

## Scaling and limits

These are measured or derived numbers, not promises. See `benchmarks/results/latest.md` and `docs/PROGRESS.md`.

- **Stateless service.** All state is in Spanner (plus the optional Redis cache), so Cloud Run can run N instances.
  - The in-process cache is refused on Cloud Run, because per-instance caches cannot be invalidated across instances.
  - Local developer login sessions live in process memory, so they work only off Cloud Run, by design.
- **Contended writes.** Redis `WATCH` retries degrade under heavy contention on one key: 40
  concurrent writers of one key on 4 replicas reached about 100 writes/s in the latest benchmark, with
  correctness kept. Contention on a single key is rare in normal use.
- **Spanner exact KNN** reads every row in the caller's scopes. Switch to ANN when one scope set
  exceeds about 50k vectors or p95 KNN exceeds 50 ms.
- **The Redis event log** scans a tenant's stream for filtered reads, which suits the `redis`
  profile's scale. The Spanner event log is indexed by `(TenantId, Actor, SessionId, Ts)`.

## What was removed, and why

The original system kept two generations of memory infrastructure: a 3,900-line Spanner client
with `hash()`-based embeddings, BigQuery telemetry, Dream Harvest, and simulated Studio features.
They were removed in favour of this engine; see `docs/audit/` (historical) and `docs/PROGRESS.md`.
The legacy Spanner tables and BigQuery datasets remain in Terraform, untouched, so that no
`terraform apply` deletes existing data.
