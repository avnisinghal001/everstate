# Everstate: Migration Plan (revision 2, "no production users")

> **Supersedes revision 1.** Revision 1 assumed live users and planned a strangler-fig migration:
> compatibility shims, shadow traffic, dual writes, a legacy data backfill and staged rollouts.
> Everstate has **zero production users and no external API consumers**, so all of that machinery
> protects nobody and costs weeks. This revision replaces it with a **direct cut-over** to one engine.
>
> The findings in `TECHNICAL_AUDIT.md` and the decisions in `TARGET_ARCHITECTURE.md` still stand,
> except where this document says otherwise (§2). Revision 1 is in git history (commit `c813f33`).

---

## 1. What changed and why

| Revision 1 (live users assumed) | Revision 2 (zero users) | Why |
|---|---|---|
| `/api/v1/memory/*` kept as a shim over the engine | Deleted | No consumer exists. A shim is a second API to secure and test. |
| Legacy routes moved group by group behind `legacy/shadow/engine` flags | All legacy routes deleted in one phase | Flags and shadow comparison protect existing traffic. There is none. |
| Backfill of legacy Spanner tables (uuid5 ids, re-embedding) | No backfill. Legacy tables are left untouched in the cloud project and are no longer read or written | The legacy embeddings are unusable anyway (`hash()`-based, audit LEG-02), and there is no user data worth migrating. Leaving the tables untouched satisfies "do not delete cloud data". |
| Dual writes during the migration window | None | Only one writer exists after the cut-over. |
| Phased production rollout | None in this work (no deploy) | Deployment is out of scope. The deploy script is fixed so the *first* deploy is safe. |

What does **not** change because users are absent: correctness under concurrency, tenant isolation,
deletion and idempotency. Those are properties of the system, not of the migration.

---

## 2. Decisions for this cut-over

| # | Decision | Reason (correctness → simplicity → maintainability → performance → extensibility) |
|---|---|---|
| D1 | `src/everstate` is the only Python package. The HTTP API, MCP server, ADK integration and CLI live inside it as *driving adapters* (`everstate/api`, `everstate/mcp`, `everstate/integrations`, `everstate/cli.py`). The architecture test keeps the core free of SDK imports. | One package, one dependency graph, one test suite. |
| D2 | A new application-service layer, `everstate/service.py` (`MemoryService`), is the **only** entry point for untrusted callers. It binds every call to an authenticated `Principal` and calls the pure `everstate/policy.py:authorize()` before touching the engine. REST, dashboard, MCP and ADK tools all go through it. | Authorization lives in one place and can be tested as a table. |
| D3 | Tenancy: a verified email in a domain listed in `EVERSTATE_ORG_DOMAINS` joins the tenant `<domain>`. Every other email gets a **personal tenant** equal to the email. Tenant admins come from `EVERSTATE_ADMINS`, scoped to their own tenant. The owner of a personal tenant is its admin. | Fixes V2-03 (everyone on `gmail.com` shared one tenant) without new tables. Secure by default. |
| D4 | Team and agent ownership become data. A small `Directory` port (teams with members and admins, agents with owners, API keys) has in-memory, Redis and Spanner adapters. | Nobody checked team or agent scopes (V2-01). Ownership must be a stored fact, not a string convention. |
| D5 | Session ids are namespaced on the server (`<email>/<client id>`). Consolidation reads only the caller's own events. | Makes cross-user consolidation (ENG-09) impossible by construction. |
| D6 | Supersession is a single atomic store operation, `MemoryStore.write_versioned()`. The planning logic is one pure function shared by every adapter, and each adapter runs it inside its own transaction (asyncio lock / Redis `WATCH`+`MULTI` / Spanner read-write transaction). Feedback and reject use `MemoryStore.update_many()` (atomic read-modify-write); promote uses `write_versioned(expect=PROPOSED)`. | Fixes ENG-01 (two concurrent writers both ACTIVE), lost feedback updates and double promotion. |
| D7 | The store, not the index, decides recall visibility. `hydrate` re-checks status, expiry and scope for every hit. A missing or stale index entry can only reduce recall, never leak data, and `reindex` repairs it. Index writes are retried. | Store and index cannot share a transaction on every backend. This makes the failure mode safe and repairable. |
| D8 | `ReplicatedStore` and `serving=redis` are removed. Redis is a cache (or, in the `redis` profile, the whole store). The `gcp` profile is Spanner store + Spanner **exact** colocated KNN + Spanner events + Redis cache + Vertex. | Removes the replication-failure class of bugs (ENG-03) and the Enterprise-only ANN dependency (ENG-13). |
| D9 | Cache generations are random tokens, not counters, and every cache failure degrades to a miss. | An evicted counter resets to 0 and can bring back stale cached recalls. A token cannot. |
| D10 | BigQuery leaves the write path. A `SpannerEventLog` adapter is added. The BigQuery event adapter is removed because rows in the streaming buffer cannot be deleted, so it cannot honour `forget`. | Deletion must reach every plane (ENG-12, research R3). |
| D11 | `forget()` cascades to the memory's whole version lineage, the source events named in its provenance, and its embedding-cache entries. It writes a content-free tombstone event. Observation events have a retention period. | "Delete" must mean the content is gone (ENG-12). |
| D12 | Consolidation is incremental and idempotent. It processes only events after the caller's last successful run for that session, and dedupe drops anything already ACTIVE or PROPOSED. A retry after success does nothing; a retry after failure redoes the work. | Retrying `end_session` must not call the LLM twice for the same events or create duplicate proposals. |
| D13 | Engine consolidation replaces Dream Harvest. Kept from Dream Harvest: multi-session consolidation, a per-session summary of event counts, the visible extraction prompt and the grounding gate. Dropped: keyword "friction" heuristics, the certify-then-write-everything bug (LEG-04), BigQuery reads. | Keep the useful behaviour, drop the incorrect parts. |
| D14 | The dashboard chat runs a memory-augmented turn through the engine's LLM port, which works with the offline, OpenAI-compatible and Gemini adapters. The chat model does **not** write memory: memories are extracted at session end through the governed consolidation path. The ADK integration is a library (`everstate.integrations.adk`) whose tools are bound to a principal. | Removes the user_id-as-tool-argument hole (LEG-06/07) and makes the chat work offline. |
| D15 | The MCP server is a thin client of `/api/v2`, authenticated with a personal API key issued from the dashboard. It has no promote tool. | One authorization path for every client. |
| D16 | Simulated features are deleted: RBAC simulator, AlphaEvolve presets, the PII flag, synthetic eval scorecards, the in-process job runner and the Studio "backend write-back" panel. Benchmarks live in `benchmarks/` and never change production settings. | Requirements 9 and 10. |
| D17 | Google Cloud SDKs, ADK and MCP become optional extras (`everstate[gcp]`, `[adk]`, `[mcp]`). The core installs only FastAPI, Redis, httpx and pydantic. | Offline development needs no cloud SDK. |
| D18 | On Cloud Run, the service refuses to start with an in-process adapter unless `EVERSTATE_ALLOW_EPHEMERAL=true`. The deploy script sets `EVERSTATE_PROFILE`. | Fixes OPS-01 (production silently ran the in-memory profile). |
| D19 | Terraform: new engine tables are **appended** to the Spanner DDL. No existing DDL statement, table or dataset is removed, because removing a DDL statement makes Terraform replace the database (data loss). | "Do not delete existing cloud data." |
| D20 | The Firestore adapters are removed: they cannot be verified against the new transactional contract without an emulator. Qdrant and Pinecone stay because the index port is unchanged and their contract tests run against fakes. *(Amended during implementation: Vertex AI Vector Search was removed as well, because it had no tests at all and pulled in `google-cloud-aiplatform`.)* | Every shipped adapter must pass the contract kit. |

---

## 3. Phases

Each phase ends with the full test suite green, a progress entry in `docs/PROGRESS.md`, and one or
more small commits on the branch `unify/single-engine`. Nothing is pushed or deployed.

### Phase 1: Core correctness and security (P0)

| Area | Change | Files |
|---|---|---|
| Atomic supersession | `write_versioned()` + pure `plan_versioned_write()`; the remember pipeline persists through it | `domain/versioning.py`, `ports`, `adapters/memory.py`, `adapters/redis/store.py`, `adapters/google/spanner.py`, `pipeline/remember.py` |
| Atomic updates | `update_many()` for feedback and reject; promote via `write_versioned(expect=PROPOSED)` | `engine.py`, adapters |
| Events | `read(session_id=, actor=)`, `delete(ids)`, retention, oldest-first contract; `SpannerEventLog` | `ports`, event adapters |
| Consolidation | actor + session filter, multi-session, incremental high-water mark, LLM timeout and retry | `pipeline/consolidate.py`, `serving/` |
| Deletion | cascade to lineage, events and embedding cache; tombstone | `engine.py` |
| Cache | token generations, fail-open cache wrapper, batched embedding-cache reads | `runtime.py`, `serving/` |
| Policy | `Principal`, tenant resolution, `authorize()` matrix | `policy.py` |
| Service | `MemoryService` (every untrusted use case) | `service.py` |
| Directory | teams, agents, API keys | `ports`, adapters |
| Config safety | refuse ephemeral adapters on Cloud Run; profile rewiring (D8) | `config.py`, `container.py` |

Acceptance:
- The contract kit gains concurrency, lineage, event-filter and delete checks, and every built-in adapter passes it.
- An authorization matrix test covers every scope × action × role.

### Phase 2: Unified integrations (P0)

- `everstate/api`: the FastAPI app with:
  - auth: Firebase session cookie, Firebase ID token, Google OIDC, IAP, API keys and the local dev login;
  - `/api/v2` routes over `MemoryService`;
  - chat, transcript import and SPA hosting.
- `everstate/mcp`: an MCP stdio server over `/api/v2`, authenticated with an API key.
- `everstate/integrations/adk.py`: principal-bound ADK tools and an agent factory.
- `everstate/cli.py`: `serve`, `ddl`, `reindex`, `health`.
- Dashboard (`web/`): the API client is rewritten for `/api/v2`, keeping the existing design system and layout.
  - The chat flow stays: capture → activity → consolidate → review → recall.
  - Studio keeps: memories with the review queue, sessions, teams and agents, API keys, and a system panel.

Acceptance:
- API tests over the real app cover every route, including cross-user and cross-tenant denials.
- MCP and ADK tools are tested against the in-process app.
- `npm run build` passes.

### Phase 3: Legacy removal and cleanup (P1)

Delete:
- the packages `src/ui_service`, `src/common`, `src/pipeline`, `src/studio`, `src/evaluation`, `src/interview_agent`, `src/preference_agent` and `src/mcp_server`;
- legacy scripts, SQL and tests;
- the two agent Cloud Run services in Terraform (they hold no data);
- unused dependencies.

Update the Dockerfile, Makefile, CI, deploy script, `pyproject.toml` and `.env.example`.

Acceptance:
- `grep` finds no import of a deleted module.
- The Docker image builds.
- The suite is green.

### Phase 4: Testing, benchmarking and validation (P1)

- Run the full suite against the in-memory backend and real Redis (Docker). Also run it against the Spanner emulator, if the emulator supports the queries.
- Concurrency stress tests: N concurrent writers must leave exactly one ACTIVE version.
- Re-run the benchmarks and report them with sample size and confidence intervals. Remove claims that cannot be reproduced.
- Start the server and exercise the dashboard flows end to end.

### Phase 5: Documentation (P1)

- Rewrite `README.md`, `docs/ARCHITECTURE.md` and `docs/ADAPTERS.md`.
- Mark the audit documents as historical.
- Finish `docs/PROGRESS.md` with what is verified, what is not, and what remains.

---

## 4. Explicitly out of scope

- Deploying, pushing to `main`, running `terraform apply`, creating paid resources.
- Deleting or migrating the legacy Spanner tables or BigQuery datasets. They stay in the cloud project
  untouched. A separate step, approved by the user, can drop them later.
- Spanner ANN / Enterprise edition, Cloud Tasks, Pub/Sub, separate agent services. `TARGET_ARCHITECTURE.md §10` says when each becomes justified.

## 5. Risks

| Risk | Mitigation |
|---|---|
| Spanner and Vertex code cannot be exercised against real services here | Fake-SDK unit tests; the Spanner emulator if available; documented as unverified in `PROGRESS.md` |
| Firebase sign-in cannot be exercised without a Firebase project | The existing verification code is kept unchanged with its unit tests; the local dev login covers the flows |
| Removing Terraform resources could destroy data if applied | Only the two stateless agent services are removed; all data resources and DDL are kept (D19) |
| The dashboard loses panels that looked impressive but were simulated | Intended (D16), and listed in `PROGRESS.md` |
