> **Historical (Phase 1 audit, before unification).** This describes the repository as it was at
> commit `c813f33`. The legacy system it audits has since been removed; see `docs/ARCHITECTURE.md`
> for the current design and `docs/PROGRESS.md` for what changed and how each finding was resolved.

# Everstate: Current Architecture (as implemented)

> Phase 1 audit, read-only. Every statement here comes from tracing code. Where the docs or README
> disagree with the code, the code wins and the gap is listed in `TECHNICAL_AUDIT.md`.
> Line numbers refer to the repository snapshot audited on 2026-12-25.

**Reading guide.** Each section starts with a technical description, then an *In plain words* box.
Terms are defined the first time they appear.

---

## 1. The one-paragraph summary

The repository contains **two memory systems that share one web process but almost no code**:

| | **New engine** (`src/everstate`, `/api/v2`) | **Legacy console stack** (`src/ui_service/server.py`, `src/common/spanner_client.py`, agents, Studio) |
|---|---|---|
| Size | ~3,000 lines, 12 HTTP routes | ~12,000 lines, 124 HTTP routes (+2 agent services, MCP server) |
| Design | Hexagonal (ports and adapters), async, typed | Procedural FastAPI routes calling one 3,897-line client class |
| Tenancy | `tenant_id` on every row and call | None: one global namespace (`org:default`, `user:local`) |
| Who uses it | Tests, benchmarks, `/api/v2` callers | **The web console, the MCP server, both ADK agents** |
| Production config | Not configured by deploy script, so it runs the in-memory `local` profile (see §8) | Spanner + BigQuery |

> **In plain words.** There is a well-designed new engine and an older application that the
> product actually runs on. They live side by side in the same server, but the website does not
> call the new engine at all. Consolidating them is the main job.

---

## 2. Processes and entry points

| # | Process | Entry point | Started by | Notes |
|---|---|---|---|---|
| 1 | **Console API + SPA** | `src/ui_service/server.py:5775 main()`; ASGI app `api` (`server.py:66`) | `Dockerfile:40` (`SERVICE_MODULE=src.ui_service.server`), `Makefile:13`, Cloud Run `everstate-console` | Hosts legacy routes, `/api/v2` (`server.py:72-74`) and the built SPA (`server.py:5746-5771`) |
| 2 | **Interview agent** | `src/interview_agent/server.py:21` (FastAPI), `:196 uvicorn.run` | Cloud Run `everstate-interview` | ADK agent; routes `/health`, `/logs/{session_id}`, `/query` |
| 3 | **Preference ("recall") agent** | `src/preference_agent/server.py:25`, `:350` | Cloud Run `everstate-recall` | ADK agent; routes `/health`, `/logs/{id}`, `/inject`, `/extract_memories`, `/query` |
| 4 | **MCP server** | `src/mcp_server/server.py:275 main()` → `server.run(transport="stdio")` | A local MCP client (IDE / desktop agent) | 6 tools over the legacy Spanner client |
| 5 | **Dream Harvest batch** | `src/pipeline/bq_to_spanner_sync.py:707 run_sync_pipeline`, `:723` | Console routes `/api/harvest*`, Studio jobs | BigQuery logs → Gemini → Spanner |
| 6 | **Studio job workers** | `src/studio/job_runner.py:176` (`ThreadPoolExecutor(max_workers=4)`, `:181`) | Inside process 1 | Background threads; SSE fan-out |
| 7 | **Benchmarks** | `benchmarks/run.py:194 main()` | `make bench`, `make bench-full` | Engine only |
| 8 | **Scripts** | `scripts/*.py`, `scripts/deploy_cloud_run_source.sh` | Developers | Seeding, live validation, deploy |
| 9 | **Landing site** | `landing/` (Vite static) | Vercel (`landing/vercel.json`) | Marketing only, no backend |

The one Docker image serves processes 1–3. The service is chosen with `SERVICE_MODULE` (`Dockerfile:22,40`).

> **In plain words.** One container image runs three different web services, depending on an
> environment variable. The MCP server runs on a developer's machine and talks straight to the database.

---

## 3. HTTP surface

### 3.1 Route inventory (console process)

| Group | Count | Backed by | Auth model |
|---|---:|---|---|
| `/api/studio/*` | 82 | `SpannerPreferenceClient`, `EvalEngine`, `AlphaEvolveEngine`, `StudioJobRunner` | Logged in + allowlist; **no per-user ownership** |
| `/api/v1/memory/*` (coding-agent memory) | 13 | `SpannerPreferenceClient` (`ScopedMemories`) | Logged in; personal scope hard-mapped to `user:local` (`server.py:5123-5131`) |
| `/api/v2/*` (engine) | 12 | `everstate.Everstate` | Logged in; tenant/actor derived from email (`v2.py:56-60`) |
| `/api/auth/*`, `/logout`, `/login*` | 6 | `firebase_session.py` | Public (exempt in middleware, `server.py:172-179`) |
| `/api/spanner/{preferences,guardrails,summaries}/{user_id}` | 3 | Legacy client | Logged in; `user_id` from URL |
| `/api/interview/query`, `/api/preference/*` | 4 | ADK agents (remote, then local fallback) | Logged in; `user_id` from body |
| `/api/harvest*`, `/api/antigravity/*`, `/api/telemetry/*`, `/api/logs/*`, `/api/lakehouse/*`, `/api/mcp/execute`, `/api/rate/*` | 11 | Legacy client, BigQuery sink | Logged in |
| SPA + static | ~8 | `StaticFiles`, `FileResponse` | Middleware |

Total: **124 legacy route decorators + 12 v2 routes**.

### 3.2 What the web console calls

`web/src/lib/api.ts` calls only `/api/studio/*`, `/api/spanner/*`, `/api/logs/*`, `/api/antigravity/*`
and `/api/telemetry/*`. **No console screen calls `/api/v2`.** Only the landing page mentions v2
(`landing/src/App.tsx`).

> **In plain words.** Every button in the product UI talks to the old code path. The new engine
> is reachable only by API clients and tests.

---

## 4. Request lifecycle (console)

```mermaid
sequenceDiagram
  participant B as Browser (SPA)
  participant MW as verify_auth_middleware (server.py:165)
  participant FS as firebase_session.py
  participant R as Route handler
  participant L as Legacy: SpannerPreferenceClient
  participant E as v2: Everstate engine
  B->>MW: request + "session" cookie
  MW->>FS: verify cookie (RS256, iss/aud/exp, email_verified, google.com, accounts:lookup)
  FS-->>MW: email or None
  alt no identity and not on Cloud Run and AUTH_DEV_BYPASS != false
    MW->>MW: email = dev-admin@<first allowed domain> (server.py:189-190)
  end
  MW->>MW: allowlist check (auth.py:50-71)
  MW->>R: request.state.user_email = email
  alt legacy route
    R->>L: user_id taken from URL/body (not from email)
  else /api/v2
    R->>E: tenant = email domain, actor = email (v2.py:56-60)
  end
```

**Sign-in flow:** Google sign-in in the browser (Firebase JS SDK) → `POST /api/auth/session` with the
ID token (`server.py:111-152`) → server verifies the token (signature, issuer, audience, expiry,
`email_verified`, provider `google.com`, sign-in less than 10 minutes old;
`firebase_session.py:192-226`) → allowlist (`auth.py:50`) → Identity Toolkit `createSessionCookie`
(`firebase_session.py:371-379`) → HttpOnly, SameSite=Lax cookie, valid 5 days (`server.py:143-151`).

Other accepted credentials (`auth.py:264-315`): a Firebase ID token as Bearer, a Google OIDC token whose
audience is `EVERSTATE_CONSOLE_URL`, or a verified IAP JWT when IAP is enabled.

> **In plain words.** Login is solid: Google signs everything, and the server checks the signature
> itself. The weak spot is what happens *after* login. The old routes ask "which user?" in the
> URL instead of using the logged-in identity.

---

## 5. The new engine (`src/everstate`)

### 5.1 Hexagonal structure

```mermaid
flowchart LR
  subgraph Core["Core: no SDK imports (enforced by tests/everstate/test_architecture.py:32)"]
    D[domain/models.py<br/>Memory, Scope, Event...]
    P[pipeline/<br/>remember · recall · consolidate]
    EN[engine.py<br/>Everstate API]
  end
  subgraph Ports["ports/__init__.py (7 Protocols)"]
    EMB[Embedder] & LLM[LLM] & ST[MemoryStore] & IX[VectorIndex] & CA[Cache] & EV[EventLog] & RS[Researcher]
  end
  subgraph Adapters
    MEM[memory.py] & LOC[local.py] & RED[redis/*] & SP[google/spanner.py] & FSR[google/firestore.py] & BQ[google/bigquery.py] & VX[google/vertex.py] & VVS[google/vector_search.py] & QD[vectordb.py Qdrant/Pinecone] & OL[ollama.py] & OA[openai.py]
  end
  EN --> P --> Ports
  Adapters -. implement .-> Ports
  CFG[config.py Settings + profiles] --> CON[container.py build_runtime] --> REG[registry.py lazy factories]
  REG --> Adapters
```

- **Ports** (`ports/__init__.py:34-179`) are `typing.Protocol` interfaces: `Embedder`, `LLM`, `Researcher`,
  `MemoryStore`, `VectorIndex`, `Cache`, `EventLog`.
- **Registry** (`registry.py:51-134`) maps `(port, name)` to a dotted factory path, which is imported only
  when that adapter is selected. Optional SDKs are not needed unless used.
- **Composition root** (`container.py:23-52`) builds the `Runtime`:
  - it wraps the embedder in `CachedEmbedder` whenever a cache is configured;
  - when `serving=redis`, it wraps the store in `ReplicatedStore(primary, redis)` and swaps the index to Redis.
- **Profiles** (`config.py:29-36`):

| Profile | store | index | cache | events | embedder | llm | serving |
|---|---|---|---|---|---|---|---|
| `local` (default) | memory | memory | memory | memory | hashing | offline | direct |
| `redis` | redis | redis | redis | redis | hashing | offline | direct |
| `gcp` | spanner | spanner (ANN) | redis | bigquery | vertex | gemini | **redis** (hot tier) |

> **In plain words.** The engine is written against seven "sockets" (ports). Each database or model
> is a "plug" (adapter). One config value picks which plugs go into which sockets. That is
> why the same code can run in a unit test, on a laptop with Redis, or on Google Cloud.

### 5.2 Domain model (`domain/models.py`)

- `Memory` (`:109-184`): `tenant_id`, `scope` (`level:id`), `kind` (fact, preference, guardrail, procedure, episode),
  `key` (canonical slot), `content`, `confidence`, `status` (proposed, active, superseded, rejected),
  `embedding`, `provenance` (source, actor, session, event_ids, model_id), `supersedes`, `version`, `expires_at`.
- `digest` (`:134-135`): sha256 of `scope|kind|key|normalised content`. It is used for idempotent writes.
- `Event` (`:237-273`): an append-only activity record (observation, recall, feedback, forget, memory.written…).
- `DeletionReceipt` (`:276-281`).

### 5.3 Write path: `remember` (`pipeline/remember.py`)

`normalize → embed → reconcile → persist → index → emit → invalidate` (`:135-136`)

1. **normalize** (`:34-49`): collapses whitespace, clamps confidence, and adds a TTL for session scope (default 24 h).
2. **embed** (`:52-61`): batch-embeds documents that have no vector yet.
3. **reconcile** (`:64-84`): for ACTIVE writes, finds active rows with the same `(scope, key)`.
   - Same digest: treated as a duplicate (no-op).
   - Different content: the old rows are marked SUPERSEDED and the new row gets `version+1` and `supersedes=old.id`.
4. **persist** (`:87-93`): one `put_many` call for the superseded and new rows.
5. **index** (`:96-110`): if the index is not colocated, upserts the new ACTIVE vectors and deletes the superseded ones.
6. **emit** (`:113-123`): one `memory.written` event per row.
7. **invalidate** (`:126-132`): bumps the per-tenant cache generation.

### 5.4 Read path: `recall` (`pipeline/recall.py`, `engine.py:139-170`)

1. Cache lookup. The key is `recall:{tenant}:{generation}:{sha256(query, scopes, k, kinds, min_sim, model)}` (`engine.py:172-176`).
2. `embed_query → vector_search(k×4) → hydrate → score → arbitrate → top_k` (`recall.py:152-153`).
   - **hydrate** (`:83-94`) re-checks status, expiry and allowed scopes against the system of record.
   - **score** (`:97-117`): `0.75·sim + 0.15·2^(−age/30d) + 0.10·confidence + 0.20·(E[utility] − 0.5)`,
     where `E[utility] = (1+helpful)/(2+helpful+unhelpful)` (`:48-51`).
   - **arbitrate** (`:120-140`) groups candidates by `key`. Guardrails win, with the broadest scope first.
     Everything else goes to the narrowest scope. The losers are returned as `suppressed` with a reason.
3. The result is written to the cache (TTL 60 s) and a `recall` event is appended (`engine.py:163-169`).

### 5.5 Learning path: `consolidate` / `end_session` (`pipeline/consolidate.py`)

`load_events → extract → ground → gate → dedupe → propose`

- **load_events** (`:76-82`) reads up to 2,000 tenant `observation` events, then filters them by `session_id` in Python.
- **extract** (`:85-104`) makes one LLM call with a JSON schema at temperature 0.
- **ground** (`:107-120`) keeps a candidate only if its `evidence` quote (at least 8 characters) appears verbatim in the source text.
- **gate** (`:123-142`) enforces confidence ≥ 0.6, a valid kind, and a key and content.
- **dedupe** (`:145-161`) compares against the target scope's active and proposed rows (up to 1,000).
- **propose** (`:164-179`) stores the rows as PROPOSED with provenance.
- `promote` (`engine.py:219-230`) sends proposals back through `remember` as ACTIVE. `reject` (`:232-238`) marks them REJECTED.

### 5.6 Other engine operations

- `feedback` (`engine.py:240-253`) increments helpful/unhelpful counters in `metadata.utility` and bumps the cache generation.
- `forget` (`:289-300`) deletes from the index, then the store, bumps the generation, appends a `forget` event and returns a receipt.
- `research` / `recall_or_research` (`:255-280`): Gemini with Google Search grounding, opt-in. Findings become PROPOSED memories.
- `reindex` (`:302-311`) rebuilds a non-colocated index from the store. **It is not exposed over HTTP or the CLI.**

### 5.7 Serving layer (`serving/__init__.py`)

- `CachedEmbedder` (`:21-54`) memoises vectors by `(model, dims, task, sha256(text))`, with a 7-day TTL.
- `ReplicatedStore` (`:57-94`) writes to the primary, then the Redis replica. Point reads go to the replica first and backfill on a miss. Listings always go to the primary.

### 5.8 Adapter catalogue

| Adapter | File | Implements | Notable mechanics |
|---|---|---|---|
| In-memory | `adapters/memory.py` | store, index, cache, events | `asyncio.Lock` on writes; brute-force cosine search; LRU+TTL cache |
| Hashing embedder / offline LLM | `adapters/local.py` | embedder, llm, researcher(none) | BLAKE2b feature hashing (stable across processes); regex extraction |
| Redis store | `adapters/redis/store.py` | store | `HASH` per memory, `ZSET` timeline, `SET` per key; `{tenant}` hash tag; `PEXPIREAT` |
| Redis index | `adapters/redis/index.py` | index | Query Engine (`FT.SEARCH` KNN, one global index, tenant TAG filter) **or** Vector Sets (one `VADD` set per tenant, `FILTER`) |
| Redis cache/events | `adapters/redis/__init__.py` | cache, events | `SET EX`, `INCR`; Streams with `XADD MAXLEN ~` |
| Spanner | `adapters/google/spanner.py` | store, index (colocated) | Table `EverstateMemories`, PK `(TenantId, MemoryId)`, TTL policy, `APPROX_COSINE_DISTANCE` or `COSINE_DISTANCE` |
| Firestore | `adapters/google/firestore.py` | store, index (colocated) | `tenants/{t}/memories/{id}`, `find_nearest` |
| BigQuery | `adapters/google/bigquery.py` | events | `insert_rows_json` per event; query for reads |
| Vertex / Gemini | `adapters/google/vertex.py` | embedder, llm, researcher | `google-genai` async client |
| Vertex Vector Search | `adapters/google/vector_search.py` | index | Namespace restricts for tenant/scope/kind |
| Qdrant / Pinecone | `adapters/vectordb.py` | index | REST via httpx |
| Ollama | `adapters/ollama.py` | embedder | EmbeddingGemma task prompts |
| OpenAI-compatible | `adapters/openai.py` | llm, embedder | httpx |

### 5.9 `/api/v2` binding (`src/ui_service/v2.py`)

- **Identity:**
  - `tenant` is the lower-cased email domain;
  - `actor` is the email;
  - the user scope is `user:<email>`;
  - the org scope is `org:<domain>` (`v2.py:38-60`).
- **Governance:** writes to `org`, `team` or `agent` become PROPOSED. Promoting or rejecting them needs an
  email listed in `EVERSTATE_ADMINS` (`v2.py:27,132,180-185`).
- **Engine instance:** one lazily created process-global engine (`v2.py:30-35`). No shutdown hook closes it.

> **In plain words.** Saving a memory works like a careful clerk:
> 1. tidy the text;
> 2. turn it into numbers (an embedding);
> 3. check whether an older version exists and archive it;
> 4. save it;
> 5. add it to the search index;
> 6. write a log entry;
> 7. tell the cache its answers are out of date.
>
> Recall is the reverse: turn the question into numbers, find similar memories, re-check them,
> score them, settle conflicts (company rules beat personal ones; personal preferences beat
> defaults), and return the best few. "Dream" consolidation reads a session's chat log, asks an
> LLM for durable facts, throws away anything it cannot quote from the log, and files the rest
> as *proposals* that a person must approve.

---

## 6. The legacy stack

### 6.1 Components

| Component | File(s) | Role |
|---|---|---|
| `SpannerPreferenceClient` | `src/common/spanner_client.py` (3,897 lines) | Data access for every legacy feature. It also holds Studio state, the RBAC simulator, the audit ledger and job persistence. It falls back to process-global dicts (`:22-24`) whenever Spanner is unavailable or errors. |
| `BigQueryTelemetrySink` | `src/common/telemetry.py` | Logs chat turns with a synchronous `insert_rows_json` (`:102`). It also appends to an unbounded global list (`:15`, `:97`). |
| Dream Harvest | `src/pipeline/bq_to_spanner_sync.py` | NREM trace analysis (`:33`) → LLM "REM" summary → certification (`:104-175`) → `upsert_user_preference` |
| Interview agent | `src/interview_agent/{agent,server}.py` | ADK agent that interviews users |
| Preference agent | `src/preference_agent/{agent,server}.py` | ADK agent whose tools read and write preferences. Each tool takes `user_id` as an **LLM-supplied argument** (`agent.py:21,48,57,103`). |
| MCP server | `src/mcp_server/server.py` | stdio FastMCP. Tools default to `user_id="demo-user-42"` (`:56-58`). `promote_scoped_memory` (`:240`) promotes to shared scopes. |
| Studio | `src/studio/{eval_engine,alpha_evolve,job_runner}.py` | Eval cases, MAP-Elites "AlphaEvolve" config search, background jobs over SSE |
| Antigravity crawler | `src/common/antigravity_crawler.py` | Imports local agent transcripts from `~/.gemini/antigravity/brain` |
| Offline mode | `src/common/offline.py` | `EVERSTATE_OFFLINE=true` turns every Google client into an in-process stand-in |

### 6.2 Legacy data model (Spanner, `sql/spanner_schema.sql`, `terraform/spanner.tf`)

| Table | Primary key | Notes |
|---|---|---|
| `UserPreferences` | `(UserId, PreferenceKey)` | `Embedding ARRAY<FLOAT64>` with no fixed length; overwritten in place (no versions) |
| `UserSessionSummaries` | `(UserId, SessionId)` | |
| `ScopedMemories` | `(ScopeType, ScopeId, MemoryKey)` | 4-scope hierarchy; **no tenant column**. Later columns added via `ALTER` (`spanner.tf:205-214`). |
| `memory_audit_ledger` | `(mutation_id)` | Studio audit |
| `MemoryObservationEvents` | `(ScopeType, ScopeId, IngestedAt, EventId)` | v1 coding-agent events, row TTL |
| `MemoryCompactionState` | `(ScopeType, ScopeId)` | Lease and high-water mark for v1 dream compaction |
| Studio metadata tables (rbac_policies, categories, jobs…) | various | Created by `ensure_studio_schema` (`spanner_client.py:2783`) and in Terraform |

BigQuery has the `everstate_telemetry` dataset with `agent_logs`, `episodes_log` and `scoped_memories_replica`
(`sql/bq_schema.sql`, `terraform/bigquery.tf`, `telemetry.py:649-1076`).

**The engine's table `EverstateMemories` (`sql/everstate_spanner.sql`) is not in Terraform.** It is
absent from `terraform/spanner.tf`, and no migration command creates it. The adapter comment refers
to an `everstate migrate` command (`adapters/google/spanner.py:190`) that does not exist
(`pyproject.toml:37-38` defines only `everstate-console`).

### 6.3 Legacy flows

```mermaid
flowchart LR
  UI[SPA Chat page] -->|/api/preference/query user_id from body| CON[Console route]
  CON -->|log_interaction sync BQ| BQ[(BigQuery agent_logs)]
  CON -->|OIDC call| PA[Preference agent service]
  PA -. on failure .-> LOCAL[Local ADK Runner + InMemorySessionService]
  PA -->|tools with LLM-chosen user_id| SPC[SpannerPreferenceClient]
  SPC --> SP[(Spanner UserPreferences / ScopedMemories)]
  SPC -. on any error .-> DICT[(process-global dicts)]
  H[/api/harvest/] --> DH[Dream Harvest] -->|reads| BQ
  DH -->|Gemini summary| G[Gemini]
  DH -->|upsert ALL extracted prefs| SPC
  MCP[MCP stdio] --> SPC
  V1[/api/v1/memory/*/] -->|keyword match, user:local| SPC
```

> **In plain words.** The legacy app stores preferences and "scoped memories" straight into
> Spanner tables. It uses a hand-written pseudo-embedding to search them, and it quietly
> switches to an in-memory copy if Spanner fails. There is no notion of company or tenant in
> those tables: all users share them.

---

## 7. External dependencies

| Dependency | Used by | How |
|---|---|---|
| Cloud Spanner | Legacy (all), engine (`gcp`) | Sync client; engine wraps it in `asyncio.to_thread` |
| BigQuery | Legacy telemetry, Dream Harvest, engine events (`gcp`) | Streaming `insertAll`, query jobs |
| Vertex AI / Gemini (`google-genai`) | Engine embedder and LLM; legacy agents, harvest, Studio | Model ids such as `gemini-3.8-flash` and `gemini-4-argon` are config defaults (`config.py:50-51`). I could not verify these ids. |
| Google ADK | Interview and preference agents | `Runner`, `InMemorySessionService` |
| Firebase Auth / Identity Toolkit | Console auth | REST plus certificate verification |
| Redis 8 / Memorystore | Engine `redis` / `gcp` profiles | `redis.asyncio` |
| Ollama (EmbeddingGemma) | Local semantic embeddings | HTTP |
| Qdrant, Pinecone, Firestore, Vertex Vector Search | Optional engine adapters | REST / SDK |
| OpenTelemetry (+ GCP trace exporter) | Legacy telemetry | `telemetry.py` |
| MCP SDK (FastMCP) | MCP server | stdio |
| Vite / React 19 / Tailwind 4 | `web/`, `landing/` | Static bundles |

---

## 8. Deployment topology (as configured)

```mermaid
flowchart TB
  U[Users] -->|HTTPS, allUsers invoker| C[Cloud Run everstate-console<br/>min 0, max 1, session affinity]
  C -->|OIDC| I[Cloud Run everstate-interview<br/>IAM invoker only]
  C -->|OIDC| R[Cloud Run everstate-recall<br/>IAM invoker only]
  C --> SP[(Spanner, 100 PU, edition not set)]
  C --> BQ[(BigQuery)]
  C --> VX[Vertex AI]
  C -.->|/api/v2 with no EVERSTATE_PROFILE| MEMORY[(in-process memory)]
```

- `terraform/cloud_run.tf:234-235`: console `min_instance_count = 0`, `max_instance_count = 1`. `:393`: `allUsers` invoker. Auth is done in the app.
- `scripts/deploy_cloud_run_source.sh:89-91`: deploy sets `--min-instances=0 --max-instances=1`. It does **not** set
  `EVERSTATE_PROFILE`, `EVERSTATE_ADMINS` or any Redis settings. As a result `/api/v2` runs the `local`
  profile (`config.py:168` defaults to `"local"`), so its memories live in process memory and disappear when
  the instance scales to zero.
- No Memorystore, no VPC connector and no `EverstateMemories` table are provisioned.
- `terraform/spanner.tf:2-7` sets no `edition`, so the instance is Standard. Spanner vector search (ANN) needs Enterprise or Enterprise Plus.

> **In plain words.** The cloud setup is sized for a demo: one console instance that sleeps
> when idle. The new engine is deployed but configured to keep its data in RAM, so in
> production its memories vanish whenever the container stops.

---

## 9. Testing and CI as they exist

- `pytest` with `testpaths = ["tests"]` (`pyproject.toml:60-67`). Engine tests run against the `local` profile, plus
  `redis` when a server is reachable (`tests/everstate/conftest.py:36-40`).
- Local run during this audit, with `EVERSTATE_OFFLINE=true` and no Redis: **132 passed, 38 skipped**. The skipped tests are 16 Redis, 2 Ollama, 2 Qdrant/Pinecone and 18 retired static-UI tests.
- CI (`.github/workflows/ci.yml`) has three jobs: Python tests (no Redis service, so the Redis tests skip), console typecheck and build, and landing build. There is no Python lint or type check, no `terraform validate` and no container build.

---

## 10. Dependency graph between modules

```mermaid
flowchart LR
  server[ui_service/server.py] --> v2[ui_service/v2.py] --> everstate[everstate/*]
  server --> spc[common/spanner_client.py]
  server --> tel[common/telemetry.py]
  server --> sync[pipeline/bq_to_spanner_sync.py] --> spc & tel
  server --> studio[studio/*] --> spc
  server --> ia[interview_agent/server.py] & pa[preference_agent/server.py] --> spc
  mcp[mcp_server/server.py] --> spc
  server --> auth[common/auth.py] --> fb[common/firebase_session.py]
  spc & tel & auth --> cfg[common/config.py]
```

`everstate/*` imports nothing from `src/common`, and nothing in the legacy tree imports `everstate` except
`v2.py`. The engine can be adopted without untangling the legacy code first.

> **In plain words.** The new engine is cleanly separated: the old code does not reach into it.
> That makes a "strangler fig" migration possible, where old routes are moved onto the new
> engine one at a time until nothing calls the old code.
