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
of every recall-cache key. Invalidation therefore costs O(1), and a lost or evicted token can
never resurrect old entries. The cache is wrapped in `SafeCache`: if Redis fails, reads become
misses and writes become no-ops. If the bump itself fails, entries can be stale for at most the
cache TTL (60 s).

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
- **Incremental and idempotent.** Each `(actor, session)` has a high-water mark, stored as the last
  `consolidation` event. A run reads only later events, with a 1 ms tie window and an id set.
  - Retrying after success: no LLM call, no new proposals.
  - Retrying after an LLM failure: the same events are reprocessed.
- **Grounding.** The evidence quote must appear in **user-authored** events. Assistant turns are
  context, never evidence. Each proposal's provenance lists the specific events that contain its
  quote.
- The **gate** rejects candidates below the confidence threshold, and **dedupe** rejects anything
  already ACTIVE or PROPOSED in the target scope. Every rejection carries a reason.
- Model calls go through `ResilientLLM`: a timeout, plus jittered retries on transient errors only.

## Deletion and retention

`forget(ids)` deletes the memory and every older version it supersedes. It also deletes the
source events its provenance names and its cached embedding vectors, and bumps the generation.
It writes a `forget` event that holds only ids and key hashes, never content. The receipt
reports counts per plane:
`store`, `index`, `versions`, `events`, `embedding_cache`, `recall_cache`.

`forget_session` removes a session's turns and working memory.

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

## Scaling and limits

These are measured or derived numbers, not promises. See `benchmarks/results/latest.md` and `docs/PROGRESS.md`.

- **Stateless service.** All state is in Spanner (plus the optional Redis cache), so Cloud Run can run N instances.
  - The in-process cache is refused on Cloud Run, because per-instance caches cannot be invalidated across instances.
  - Local developer login sessions live in process memory, so they work only off Cloud Run, by design.
- **Contended writes.** Redis `WATCH` retries degrade under heavy contention on one key: 40
  concurrent writers of one key reached roughly 30–60 writes/s in the benchmark, with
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
