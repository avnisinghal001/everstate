# Adapters and custom layers

Everstate's engine never imports a database, cloud SDK or model client. It talks to eight
**ports**, which are Python `Protocol`s in [`src/everstate/ports`](../src/everstate/ports/__init__.py).
Every backend is an **adapter** that implements one port, a **registry** maps `(port, name)` to a
factory, and **configuration** picks the name. Swapping Redis for Spanner, or Ollama for Vertex
AI, is a setting, not a code change.

```
              ┌──────────────────────────── Everstate engine ────────────────────────────┐
  config ──▶  │ remember · recall · consolidate · promote · reject · feedback · forget       │
              └──┬────────┬──────────┬───────────┬──────────┬──────────┬─────────┬───────┬──┘
             Embedder    LLM    MemoryStore  VectorIndex  EventLog  Directory   Cache  Researcher   ← ports
                │         │          │           │           │          │         │        │
     hashing·ollama  offline   memory·redis  memory·redis  memory   memory    memory    none
     vertex·openai*  gemini    spanner       spanner        redis    redis     redis     gemini_search
                     openai*   sqlite†       qdrant·pinecone spanner  spanner   none      (opt-in, billed)
```
`*` = any OpenAI-compatible endpoint · `†` = worked example in `examples/`

## The ports and their contracts

The contract kit (`everstate.testing`) checks every rule below. Each built-in adapter passes it
in `tests/everstate/test_contracts.py`, against the in-process backend and real Redis 8, and in
`test_spanner_emulator.py` against the Cloud Spanner emulator.

| Port | Responsibility | Contract highlights |
|---|---|---|
| `MemoryStore` | system of record | tenant-partitioned; `get_many` keeps id order; `find` filters scope/status/kind/key newest first; expired rows never returned; **`write_versioned` is atomic: N concurrent writers of one (scope, key) leave exactly one ACTIVE row with versions 1..N; promotion with `expect=PROPOSED` succeeds once; `update_many` loses no concurrent updates** (`check_store`, `check_store_concurrency`) |
| `VectorIndex` | nearest-neighbour search | cosine in [-1, 1], best first; scope and kind filters applied before ranking; tenant isolation; deletes and expiries respected; `colocated=True` when vectors live in the store rows (Spanner) |
| `EventLog` | append-only activity | tenant-isolated; chronological; filters on kind, `since_ts` (exclusive), session and actor; `limit` keeps the oldest matches, or the newest with `newest=True`; expired events hidden; `delete(ids)` |
| `Directory` | coordination facts: teams, agents, API keys and consolidation checkpoints | JSON documents per (tenant, kind, id); `update` is an atomic read-modify-write; ordered `list` |
| `Cache` | bytes KV with TTL | missing returns `None`; `get_many` keeps order. The runtime wraps it in `SafeCache`, so failures degrade to misses |
| `Embedder` | text to unit vectors; `model_id`, `dimensions` | `task=QUERY` vs `DOCUMENT`; deterministic for a given model |
| `LLM` | text or schema-constrained JSON | honours `json_schema`; reports `model_id` |
| `Researcher` | look things up outside memory | returns sourced findings; the engine files them as *proposals* |

## Built-in adapters

| Port | Name | Backend | Verified against |
|---|---|---|---|
| store / events / directory / cache | `memory` | in-process | contract kit |
| store | `redis` | Redis 8 / Memorystore; `{tenant}` hash tags (cluster-safe), WATCH/MULTI transactions | contract kit on Redis 8.2 |
| index | `redis` | `auto` picks the **Query Engine** (`FT.*`) or Redis 8 **Vector Sets** (`VADD`/`VSIM`) | both engines on Redis 8.2 |
| events / directory / cache | `redis` | Streams (capped per tenant) / hashes / strings | contract kit on Redis 8.2 |
| store / events / directory | `spanner` | Cloud Spanner tables ([DDL](../sql/everstate_spanner.sql)); read-write transactions | contract kit on the Spanner emulator |
| index | `spanner` | exact `COSINE_DISTANCE` via the covering `ByScope` index (default), or ANN `APPROX_COSINE_DISTANCE` (Enterprise) | emulator (exact); ANN not exercised |
| index | `memory` | exact cosine scan, O(n) | contract kit |
| index | `qdrant`, `pinecone` | REST | contract kit against fakes; live tests need credentials |
| embedder | `vertex` | Vertex AI (`gemini-embedding-001` by default) | fake SDK only |
| embedder | `ollama` | local EmbeddingGemma | live (Docker) |
| embedder | `hashing` | deterministic lexical baseline (BLAKE2b, stable across processes) | unit tests |
| embedder / llm | `openai_compatible` | any `/v1` endpoint; `EVERSTATE_LLM_MODEL` required | unit tests |
| llm | `gemini` | Vertex AI, structured output; `EVERSTATE_LLM_MODEL` required | fake SDK only |
| llm | `offline` | rule-based stand-in for tests and offline demos | unit tests |
| researcher | `none`, `gemini_search` | Gemini grounded with Google Search, billed per request, opt-in | fake SDK only |

Removed in the unification: the Firestore store and index, the Vertex AI Vector Search index,
the BigQuery event log (it cannot delete rows still in the streaming buffer, so it could not
honour `forget`), and `ReplicatedStore` (Redis as a second copy of the truth).

## Writing your own adapter (four steps)

**1. Implement the port.** Use async methods with the tenant as the first argument, and import
nothing beyond `everstate.domain`, `everstate.ports` and `everstate.vectors`. A `MemoryStore`
implements `write_versioned` by running the shared planner inside the backend's own atomic unit:

```python
from everstate.domain import plan_versioned_write

async def write_versioned(self, memory, *, expect=None):
    async with self.transaction() as tx:                      # your backend's atomic unit
        current = await tx.get(memory.tenant_id, memory.id)
        active = await tx.active_rows(memory.tenant_id, memory.scope, memory.key)
        outcome, rows = plan_versioned_write(memory, active, current, expect)
        await tx.put_many(rows)
        return outcome
```

**2. Prove it with the contract kit**, which runs the same checks as for every built-in adapter:

```python
from everstate.testing import check_store, check_store_concurrency
await check_store(MyStore())
await check_store_concurrency(MyStore())
```

**3. Register a factory.** A factory receives `settings` and a `BuildContext`. Use
`ctx.resource(name, builder)` to share one client across ports, and `ctx.on_close` to release it.

```python
from everstate.registry import registry

@registry.register("store", "mystore")
def build_mystore(settings, ctx):
    return MyStore(ctx.resource("mystore", lambda: connect(settings)))
```

**4. Select it** with `EVERSTATE_STORE=mystore` (or `Settings(store="mystore")`).

The complete worked example is [`examples/sqlite_store.py`](../examples/sqlite_store.py): a
durable, transactional `MemoryStore` on stdlib SQLite. Its test runs both contract checks and
confirms that data survives a restart.

## Custom pipeline layers

```
remember     normalize → embed → persist → index → invalidate → emit
recall       embed_query → vector_search → hydrate → score → arbitrate → top_k
consolidate  load_events → extract → ground → gate → dedupe → propose
```

A stage is any object with a `name` and `async __call__(state) -> state`. Pipelines are
immutable values with `insert_after`, `insert_before`, `replace` and `without`:

```python
from everstate import Everstate, build_runtime
from everstate.pipeline import build_recall_pipeline
from examples.mmr_rerank import MMRRerank

recall = build_recall_pipeline().replace("top_k", MMRRerank(lambda_=0.7))
es = Everstate(build_runtime(settings), recall=recall)
```

Every stage's wall time lands in `result.trace["stages_ms"]`. Keep `hydrate` in the recall
pipeline: it is the stage that guarantees the index can never leak a row the store no longer
allows.

## Composition (`everstate/container.py`)

- Every cache is wrapped in `SafeCache` (fail-open).
- The embedder is wrapped in `ResilientEmbedder` (timeout + retries) and, unless `cache=none`,
  in `CachedEmbedder`; `forget()` drops cached vectors for deleted content.
- The LLM is wrapped in `ResilientLLM`, which applies a timeout and jittered retries on transient
  errors only, and raises a single `LLMError`.
