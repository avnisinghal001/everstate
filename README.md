<div align="center">

<img src="docs/assets/brand/logo.svg" alt="Everstate" width="300">

### Governed long-term memory for AI agents

**One memory engine behind your dashboard, REST API, MCP coding agents and ADK agents.**<br>
Grounded consolidation, human review, atomic versioning and deletion that actually deletes.

<p>
  <a href="LICENSE"><img alt="License: Apache 2.0" src="https://img.shields.io/badge/license-Apache%202.0-D97757?style=flat-square"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-141413?style=flat-square">
  <img alt="Ports and adapters" src="https://img.shields.io/badge/architecture-ports%20%26%20adapters-141413?style=flat-square">
</p>

[Quick start](#quick-start) · [Architecture](docs/ARCHITECTURE.md) · [Adapters](docs/ADAPTERS.md) ·
[Benchmarks](#benchmarks) · [Status](#status-what-is-verified-and-what-is-not)

</div>

---

## In one minute

Most assistants forget you when a chat ends, and the ones that remember usually let a model
decide what to keep, with no way to check it, correct it or delete it.

Everstate records what happens in each session and distils it into **proposed** memories that
must quote your own words. Nothing is recallable until a person approves it. Approved memories
come back with an explanation of why each one was chosen.

| For a product team | For an engineer |
|---|---|
| Assistants that learn preferences across sessions | `observe → consolidate → promote → recall → feedback → forget` |
| Company and team rules every agent respects | org ▸ team ▸ agent ▸ user ▸ session scopes, one authorization policy |
| Agents can suggest, people approve | agent tools (MCP, ADK) only create proposals |
| "Forget me" that works | `forget` removes every version, the source turns and cached vectors |
| Runs offline, on Redis, or on Google Cloud | `local` · `redis` · `gcp` profiles, same engine and tests |

## How it works

```mermaid
flowchart LR
  O[observe<br/>chat turns, imports, tools] --> EL[(event log<br/>per user · session)]
  EL --> X[consolidate<br/>LLM + JSON schema] --> G{grounded in your words?<br/>confident? new?}
  G -- no --> RJ[rejected, with reason]
  G -- yes --> PR[proposals<br/>quarantined]
  PR --> RV{review<br/>you · team admin · tenant admin}
  RV -- approve --> MS[(memory<br/>versioned · scoped)]
  MS --> RC[recall<br/>similarity · recency · confidence · usefulness<br/>→ scope arbitration]
  RC --> AG[agent prompt] -- helpful / not --> RC
```

Every client authenticates, gets bound to an identity, and calls `MemoryService`, which asks
one pure function (`policy.authorize`) whether the action is allowed on that scope. See
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the write path (atomic supersession), the read path
(the store re-checks every index hit), consolidation (incremental and idempotent) and deletion.

## Quick start

**Requirements:** Python 3.11+, [`uv`](https://docs.astral.sh/uv/), Node 20.19+.
Docker is optional; you need it only for Redis 8, the Spanner emulator and Ollama.
Everstate ships as this repository, not as a package on PyPI.

```bash
git clone https://github.com/avnisinghal001/everstate.git && cd everstate
make install                      # Python (all extras) + dashboard + landing
make build && make api            # dashboard + API on http://localhost:8080 (local profile)
```

Open <http://localhost:8080>, choose **Continue as local developer** and pick any email. Sign in
again with a different email to see that users are isolated. The `local` profile is in-process
and uses a rule-based stand-in LLM. It loses data on restart, and it refuses to start on Cloud Run.

```bash
make test                         # in-process suite (Redis / emulator / Ollama tests skip)
make emulators && make test-all   # the same suite against Redis 8 and the Cloud Spanner emulator
```

### As a library

```python
from everstate import Everstate, MemoryService, principal_for

async with Everstate.from_env() as engine:                   # EVERSTATE_PROFILE=local | redis | gcp
    ada = MemoryService(engine, principal_for("ada@acme.com", org_domains=["acme.com"]))
    await ada.observe("My favorite language is Python.", session="s-42")
    state = await ada.consolidate(["s-42"])                    # grounded proposals, quarantined
    await ada.promote([p.id for p in state.proposals])         # you approve your own memory
    hits = await ada.recall("which language should I use?")
    prompt_context = hits.context_block()                      # + hits.trace["stages_ms"]
```

`Everstate` (the engine) is the trusted, tenant-bound core. `MemoryService` is the
authorization boundary, and every untrusted caller goes through it.

### Over HTTP

The tenant and the user always come from authentication: a Firebase session, a Firebase ID token,
a Google OIDC token, IAP, or a personal API key (`Authorization: Bearer es_…`).

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/v2/memories` | write (personal → active; shared scopes → proposal) |
| `GET` | `/api/v2/memories`, `/memories/{id}/history` | list by scope/status; version history |
| `POST` | `/api/v2/recall` | ranked, scope-arbitrated recall with trace |
| `POST` | `/api/v2/observe`, `/sessions/{id}/import` | record turns; import a transcript (safe to retry) |
| `GET` / `POST` | `/api/v2/export`, `/api/v2/import` | export memories; import them (idempotent, per-item errors) |
| `POST` | `/api/v2/sessions/{id}/end`, `/consolidate` | consolidate one or several sessions |
| `GET` / `POST` | `/api/v2/proposals`, `/proposals/promote`, `/proposals/reject` | review queue |
| `POST` | `/api/v2/chat` | memory-augmented chat turn (reads memory, never writes it) |
| `POST` | `/api/v2/feedback`, `/memories/delete` | usefulness; cascading delete with a receipt |
| `GET` / `DELETE` | `/api/v2/sessions`, `/sessions/{id}` | sessions; delete a session's turns |
| `*` | `/api/v2/teams`, `/agents`, `/api-keys` | directory and access |
| `GET` | `/api/v2/me`, `/health`, `/describe` | identity, adapters and health, pipelines and recall settings |

### From a coding agent (MCP)

Create an API key in the dashboard (**API keys & MCP**), then point your MCP client at
`python -m everstate.mcp` with `EVERSTATE_URL` and `EVERSTATE_API_KEY` set. The tools are
`recall`, `remember`, `observe`, `end_session` and `list_proposals`. There is no approve tool:
what an agent writes waits for you.

### From an ADK agent

```python
from everstate.integrations.adk import build_agent, EverstateMemoryService
agent = build_agent(MemoryService(engine, principal), model="<your Gemini model id>")
```

The tools are bound to the principal. No tool takes a user id.

## Configuration

Pick a profile, then override any single port. Every variable is documented in [`.env.example`](.env.example).

| Profile | Store · index · events · directory | Cache | Embeddings · LLM | Durable |
|---|---|---|---|---|
| `local` | in-process | in-process | hashing · offline rules | no |
| `redis` | Redis 8 / Valkey (Query Engine or Vector Sets, Streams) | Redis | any | as Redis is configured |
| `gcp` | Spanner (exact KNN in-row; ANN optional on Enterprise) | Redis or none | Vertex AI · Gemini (`EVERSTATE_LLM_MODEL` required) | yes |

Tenancy:
- `EVERSTATE_ORG_DOMAINS` lists the domains that form shared organisations; every other email gets a personal tenant.
- `EVERSTATE_ADMINS` names the admins of those organisations.
- `AUTH_ALLOWED_EMAILS` controls who may sign in at all.

## The dashboard

<table>
<tr>
<td width="50%"><img src="docs/assets/ui/chat.png" alt="Chat"><br><sub><b>Chat & recall</b>: capture a session; the assistant reads memory but never writes it</sub></td>
<td width="50%"><img src="docs/assets/ui/consolidate.png" alt="Consolidate"><br><sub><b>Consolidate</b>: grounded proposals, quoting your words as evidence</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/assets/ui/recall.png" alt="Recall"><br><sub><b>Recall</b>: score components, stage timings, suppressions, feedback</sub></td>
<td width="50%"><img src="docs/assets/ui/memories.png" alt="Memories"><br><sub><b>Memories</b>: by scope, with versions, provenance and delete receipts</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/assets/ui/access.png" alt="API keys"><br><sub><b>API keys & MCP</b>: connect agents as yourself</sub></td>
<td width="50%"><img src="docs/assets/ui/system.png" alt="System"><br><sub><b>System</b>: the adapters this deployment really runs on</sub></td>
</tr>
</table>

## Benchmarks

`python -m benchmarks.run` (or `make bench`, `make bench-full`) writes JSON and
[`benchmarks/results/latest.md`](benchmarks/results/latest.md). The suites are:
- **Quality:** 40 hand-written questions, each reworded to share almost no words with the memory that answers it,
  hidden among 200 look-alike distractors.
- **Relevance:** calibration questions (direct, indirect and multi-memory, plus 56 that memory cannot answer)
  choose the floor. A held-out set (another person and workplace, written separately) only evaluates it.

Latest run: 26 Dec 2026, MacBook (Apple silicon) shared with unrelated workloads, Redis 8.2 and Ollama in Docker.
Results were identical in-process and on Redis. Treat the latencies as indicative.

| Embedder | Recall@1 [95% CI] | Recall@5 | Query embedding p50 | Retrieve p50 (Redis) | Repeated question (Redis) |
|---|---:|---:|---:|---:|---:|
| EmbeddingGemma (BF16, CPU in Docker) | 0.68 [0.52, 0.80] | 0.78 | 1.9–2.1 s | 4.0 ms | 1.5 ms |
| Hashing (lexical baseline, no model) | 0.15 [0.07, 0.29] | 0.15 | 0.05 ms | 2.1 ms | 0.8 ms |

| Relevance, EmbeddingGemma, held-out set | Floor 0.1 (old default) | Floor 0.32 (calibrated) |
|---|---:|---:|
| F1 (missed and irrelevant memories weigh the same) | 0.16 | **0.63** |
| Relevant memories found: all / direct / indirect / multi-memory | 94% / 100% / 100% / 83% | 56% / 100% / 50% / 33% |
| Unrelated memories returned with each answerable question | 6.85 | **0.15** |
| Unrelated questions that return nothing | 4% | **86%** (82% among 200 look-alikes) |

| Correctness check | Result |
|---|---|
| 40 concurrent writes of one key through 4 engine replicas on one Redis | 40 versions stored, **exactly 1 ACTIVE** |
| Scope precedence (3 hand-written conflicts) | 3 / 3 |
| Grounding gate on a **scripted** list of 8 candidates (not a live model) | 0 / 3 fabricated accepted, 4 / 4 grounded kept |

How to read these honestly:
- **Embedding the question is the cost of a new query.** EmbeddingGemma's default BF16 build runs slowly on
  Ollama's CPU backend in Docker. Its Q8 QAT build measured 0.2–0.3 s with the same quality, but switching models
  needs a re-embedding job that does not exist yet. A repeated question is served from the cache.
- **Indirect questions are the gap.** A dinner question against a vegetarian preference scores about 0.2, where
  most unrelated questions also find a match. No similarity rule tried recovers them without flooding unrelated
  context (`docs/PROGRESS.md`, "Release-readiness pass"); a reasoning reranker is on the roadmap.
- **Scaling** (hashing embedder, 25 Dec 2026): Redis retrieval p50 is 5.4 ms at 1k memories and 10.4 ms at 10k;
  an in-process exact scan is 91 ms and 563 ms.
- **This is a synthetic workload.** Public long-memory benchmarks are on the roadmap.

## Deploy

| Target | How |
|---|---|
| Docker | `docker compose up console` (service + Redis 8 + Ollama), or `docker build -t everstate .` |
| Google Cloud infrastructure | `terraform/`: Spanner tables (appended to the existing database), one Cloud Run service, IAM |
| Cloud Run | `scripts/deploy_cloud_run_source.sh` (requires `GOOGLE_CLOUD_PROJECT`, `EVERSTATE_LLM_MODEL`, `AUTH_ALLOWED_EMAILS`) |
| Landing site | `landing/` static Vite build |

The service refuses to start on Cloud Run with any in-process or stand-in adapter, so a missing
profile fails the deploy instead of silently losing data. Terraform keeps the legacy Spanner tables
and BigQuery datasets untouched, so no `apply` deletes existing data. Drop them deliberately if you
no longer need them.

## Repository layout

```
src/everstate/
  domain/          memories, scopes, events, versioning rule, directory records (pure)
  ports/           the eight interfaces
  pipeline/        remember · recall · consolidate stages
  engine.py        the trusted engine (tenant-bound lifecycle)
  policy.py        who may do what to which scope (pure)
  service.py       MemoryService: the authorization boundary for every client
  serving/         SafeCache, CachedEmbedder, ResilientLLM / ResilientEmbedder
  adapters/        memory · local · redis/ · google/ (spanner, vertex) · ollama · openai · vectordb
  api/             FastAPI app, authentication, /api/v2 routes, dashboard hosting
  mcp/             MCP server (thin client of /api/v2)
  integrations/    Google ADK tools, agent factory and memory service
  cli.py           python -m everstate serve | ddl | health | reindex
web/               dashboard (Vite + React + TypeScript)
benchmarks/        datasets, runner, results
examples/          custom transactional store (SQLite), custom recall stage (MMR)
docs/              ARCHITECTURE · ADAPTERS · PROGRESS · audit/ (historical)
terraform/ sql/    Google Cloud infrastructure; generated Spanner DDL
tests/             engine laws, contracts, policy matrix, service, API, auth, integrations
```

## Status: what is verified and what is not

**Verified in this repository** (`docs/PROGRESS.md` has the details):
- the full test suite passes in-process, against Redis 8.2 and against the Cloud Spanner emulator,
  and with a core install that has no Google SDKs;
- the dashboard flows were driven end to end in a headless browser;
- semantic recall with EmbeddingGemma on the unified engine, in-process and on Redis (Benchmarks above);
- the landing page's Python, ADK, LangGraph, MCP and REST examples, each run against this code;
- the Docker image builds, serves, and refuses ephemeral adapters on Cloud Run;
- `terraform validate` passes.

**Not verified:**
- Live Google Cloud: Spanner (the ANN mode, real contention and latency), Vertex AI embeddings and
  Gemini calls, Firebase sign-in, and Cloud Run with multiple instances.
- The configured Gemini model ids. Set `EVERSTATE_LLM_MODEL` to an id that exists in your project.
- Qdrant and Pinecone against live services.
- Recall quality with Vertex AI or OpenAI-compatible embeddings (their relevance floor is uncalibrated).

**Next:**
1. Run the `gcp` profile against a real project.
2. A re-embedding job for model changes, and relevance calibration for every embedder.
3. A reasoning step for questions whose answer needs inference.
4. Public long-memory benchmarks, and background consolidation if p95 end-session latency requires it.

## Contributing

Start with [CONTRIBUTING.md](CONTRIBUTING.md), and report vulnerabilities privately as described in
[SECURITY.md](SECURITY.md). Release notes are in [CHANGELOG.md](CHANGELOG.md).

## License

Apache 2.0. See [LICENSE](LICENSE).
