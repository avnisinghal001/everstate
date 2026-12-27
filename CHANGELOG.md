# Changelog

## 2.0.0 (unreleased, branch `unify/single-engine`)

One engine, one service. Breaking changes throughout (there were no production users).

- **Single implementation.** The legacy console API, its 3,900-line Spanner client, BigQuery
  telemetry, Dream Harvest and the two agent services are gone. Everything (dashboard, REST,
  MCP, ADK, CLI) goes through `everstate.service.MemoryService` and the engine.
- **Correctness.** Atomic supersession (`write_versioned`) on every store; once-only promotion;
  lost-update-free feedback; incremental, idempotent consolidation; cascading `forget`
  (versions, source events, cached vectors) with content-free tombstones; stale-index safety
  and `reindex`; random cache generation tokens; fail-open cache; LLM/embedder timeouts and retries.
- **Security.** One pure `policy.authorize`; personal tenants for non-organisation domains;
  team/agent ownership in a `Directory` port; server-namespaced sessions; consolidation reads
  only the caller's events; hashed personal API keys; agent tools only propose.
- **Operations.** Refuses to start on Cloud Run with in-memory adapters; Spanner is the single
  system of record in the `gcp` profile (exact KNN, no Enterprise edition needed); stateless
  multi-instance Cloud Run; GCP/ADK/MCP are optional extras.
- **Removed (simulated or unverifiable):** AlphaEvolve presets, RBAC simulator, PII toggle,
  synthetic eval scorecards, in-process job runner, Firestore and Vertex Vector Search adapters,
  default model ids that could not be verified.
- **Tests:** contract kit extended with concurrency checks; suites run against Redis 8 and the
  Cloud Spanner emulator in CI.
- **Recall relevance:** the similarity floor is calibrated per embedding model (EmbeddingGemma
  0.32, Youden-optimal on answerable and unanswerable benchmark questions), so unrelated
  questions return nothing; `benchmarks.run --suites relevance` calibrates other models.
- **Honest recall timings:** a cache hit reports its own lookup and validation, not the timings
  of the computation that filled it.
- **Imports:** validated per item, safe to retry (already-present memories, pending proposals
  and transcript turns are skipped), with progress and partial results in the dashboard.
- **Concurrent-safe imports:** imported proposals are created at most once (content-derived ids plus a
  create-once rule in the shared write plan), transcript imports take a short lease (409 for a concurrent
  duplicate), the last valid value per key wins within a file (also across the dashboard's batches), and
  import fields are validated strictly.
- **Recall cache keys** include the effective relevance floor and scoring settings.
- **Relevance study:** calibration and held-out question sets (direct, indirect, multi-memory, unanswerable)
  in the benchmark; the EmbeddingGemma floor stays at 0.32 (no similarity rule recovered indirect matches).
- **Landing site:** the Get started, Frameworks and Roadmap sections and the hero diagram restored from the
  deployed site, with every claim, command and example corrected and verified against the code.
- **Durability reporting:** in-memory storage, a process-local cache and stand-in models are
  reported separately, and Redis persistence (AOF/RDB) is probed, so an offline LLM is no longer
  reported as data loss. Embedding timeouts scale with batch size.


## 1.0.0

First public release.

- **Engine:** ports-and-adapters memory engine: `remember`, `recall`, `observe`,
  `end_session`, `promote`, `feedback`, `forget`, with scope arbitration and grounded
  consolidation.
- **Adapters:** in-process, Redis 8 (Vector Sets / Query Engine), Ollama, Spanner,
  Vertex AI, BigQuery, Firestore, Qdrant, Pinecone, OpenAI-compatible.
- **API and console:** `/api/v2` with identity binding and governance; review-first
  console (Vite + React); MCP server.
- **Benchmarks:** reproducible runner with pinned model ids.
- **Infrastructure:** Dockerfile, docker-compose simulator, Terraform for Google Cloud.
- **Site:** isometric line-art landing page.
