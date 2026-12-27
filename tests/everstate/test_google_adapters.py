"""Google Cloud adapters, verified without credentials via fake SDK objects.

Live behaviour is covered by tests marked `live_gcp` (RUN_GCP_LIVE_TESTS=1)."""

from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

pytest.importorskip("google.cloud.spanner", reason="needs the gcp extra")
pytest.importorskip("google.genai", reason="needs the gcp extra")

from everstate import Settings  # noqa: E402
from everstate.adapters.google import spanner as sp  # noqa: E402
from everstate.adapters.google.vertex import GeminiLLM, VertexEmbedder  # noqa: E402
from everstate.adapters.memory import InMemoryStore, InMemoryVectorIndex  # noqa: E402
from everstate.container import build_runtime  # noqa: E402
from everstate.domain import Memory, MemoryKind, MemoryStatus, Provenance, Scope  # noqa: E402
from everstate.ports import EmbedTask, LLMRequest  # noqa: E402
from everstate.registry import Registry, registry as default_registry  # noqa: E402
from everstate.serving import SafeCache, unwrap  # noqa: E402



# ---------------------------------------------------------------- Spanner
def test_spanner_ddl_has_tables_indexes_and_ttl():
    stmts = sp.ddl("EverstateMemories", "EverstateMemoriesByEmbedding", 768)
    joined = "\n".join(stmts)
    assert "Embedding ARRAY<FLOAT32>(vector_length=>768)" in joined
    assert "ROW DELETION POLICY (OLDER_THAN(ExpiresAt, INTERVAL 0 DAY))" in joined
    assert "PRIMARY KEY (TenantId, MemoryId)" in joined
    assert "CREATE INDEX EverstateMemoriesByKey ON EverstateMemories(TenantId, ScopeKey, MemKey, Status)" in joined
    assert "EverstateMemoriesByScope" in joined and "STORING (Kind, Embedding, EmbeddingModel, ExpiresAt)" in joined
    assert "CREATE TABLE EverstateEvents" in joined and "CREATE TABLE EverstateDirectory" in joined
    assert "CREATE VECTOR INDEX" not in joined                       # ANN (Enterprise) is opt-in
    assert "CREATE VECTOR INDEX EverstateMemoriesByEmbedding" in "\n".join(sp.ddl(ann=True))


def test_spanner_ann_and_exact_queries():
    ann = sp.SpannerVectorIndex(None, "T", "TIdx", 768, "ann", 24)._sql(scoped=True, kinds=False)
    assert "T@{FORCE_INDEX=TIdx}" in ann
    assert ann.count('APPROX_COSINE_DISTANCE(Embedding, @q, options => JSON \'{"num_leaves_to_search": 24}\')') == 1
    assert "Embedding IS NOT NULL" in ann and "TenantId = @tenant" in ann and "ScopeKey IN UNNEST(@scopes)" in ann
    assert ann.rstrip().endswith("ORDER BY Dist LIMIT @k")
    exact = sp.SpannerVectorIndex(None, "T", "TIdx", 768, "exact", 24)._sql(scoped=True, kinds=True)
    assert "COSINE_DISTANCE(Embedding, @q)" in exact and "T@{FORCE_INDEX=TByScope}" in exact
    assert "Kind IN UNNEST(@kinds)" in exact
    unscoped = sp.SpannerVectorIndex(None, "T", "TIdx", 768, "exact", 24)._sql(scoped=False, kinds=False)
    assert "FORCE_INDEX" not in unscoped


class _FakeBatch:
    def __init__(self, sink):
        self.sink = sink

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def insert_or_update(self, table, columns, values):
        self.sink.append((table, columns, values))


@pytest.mark.asyncio
async def test_spanner_store_writes_tenant_first_rows_with_vectors():
    sink: list = []
    db = SimpleNamespace(batch=lambda: _FakeBatch(sink))
    store = sp.SpannerMemoryStore(db, "EverstateMemories")
    m = Memory(tenant_id="acme", scope=Scope.parse("user:ada"), kind=MemoryKind.FACT, key="k", content="c",
               provenance=Provenance("api", "ada"), embedding=[0.1, 0.2])
    await store.put(m)
    table, columns, values = sink[0]
    row = dict(zip(columns, values[0]))
    assert table == "EverstateMemories" and columns[:2] == ("TenantId", "MemoryId")
    assert row["TenantId"] == "acme" and row["Embedding"] == [0.1, 0.2] and row["ScopeKey"] == "user:ada"


class _FakeTransaction:
    """Answers the two reads write_versioned makes and records the buffered mutation."""

    def __init__(self, rows):
        self.rows, self.writes = rows, []

    def execute_sql(self, sql, params, param_types):
        if "MemoryId IN UNNEST(@ids)" in sql:
            hits = [m for m in self.rows if m.id in params["ids"]]
        else:
            hits = [m for m in self.rows if m.scope.key == params["scope"] and m.key == params["key"]
                    and m.status is MemoryStatus.ACTIVE]
        return [(m.to_dict(), m.embedding) for m in hits]

    def insert_or_update(self, table, columns, values):
        self.writes += [dict(zip(columns, v)) for v in values]


@pytest.mark.asyncio
async def test_spanner_write_versioned_supersedes_inside_one_transaction():
    old = Memory(tenant_id="acme", scope=Scope.parse("user:ada"), kind=MemoryKind.FACT, key="editor",
                 content="Ada uses Vim.", provenance=Provenance("api", "ada"), embedding=[1.0, 0.0])
    txn = _FakeTransaction([old])
    calls = []
    db = SimpleNamespace(run_in_transaction=lambda fn: calls.append(fn) or fn(txn))
    store = sp.SpannerMemoryStore(db, "EverstateMemories")
    new = Memory(tenant_id="acme", scope=old.scope, kind=MemoryKind.FACT, key="editor", content="Ada uses Zed.",
                 provenance=Provenance("api", "ada"), embedding=[0.0, 1.0])
    outcome = await store.write_versioned(new)
    assert len(calls) == 1                                           # reads and writes in one transaction
    assert outcome.written.supersedes == old.id and outcome.written.version == 2
    statuses = {w["MemoryId"]: w["Status"] for w in txn.writes}
    assert statuses == {old.id: "superseded", new.id: "active"}


# ---------------------------------------------------------------- Vertex AI
class _FakeModels:
    def __init__(self):
        self.calls = []

    async def embed_content(self, model, contents, config):
        self.calls.append((model, list(contents), config))
        return SimpleNamespace(embeddings=[SimpleNamespace(values=[3.0, 4.0]) for _ in contents])

    async def generate_content(self, model, contents, config):
        self.calls.append((model, contents, config))
        return SimpleNamespace(text='{"ok": true}', candidates=[SimpleNamespace(finish_reason="STOP")],
                               usage_metadata=SimpleNamespace(prompt_token_count=7, candidates_token_count=3))


def _fake_client():
    models = _FakeModels()
    return SimpleNamespace(aio=SimpleNamespace(models=models)), models


@pytest.mark.asyncio
async def test_vertex_embedder_respects_single_input_models_and_task_types():
    client, models = _fake_client()
    emb = VertexEmbedder(client, "gemini-embedding-001", 2, batch_size=64)
    vecs = await emb.embed(["a", "b", "c"], task=EmbedTask.QUERY)
    assert len(models.calls) == 3                                   # one input per request
    assert models.calls[0][2].task_type == "RETRIEVAL_QUERY" and models.calls[0][2].output_dimensionality == 2
    assert all(math.isclose(sum(x * x for x in v), 1.0) for v in vecs)  # renormalised

    client2, models2 = _fake_client()
    await VertexEmbedder(client2, "text-embedding-005", 2, batch_size=64).embed(["a", "b", "c"])
    assert len(models2.calls) == 1 and models2.calls[0][2].task_type == "RETRIEVAL_DOCUMENT"


@pytest.mark.asyncio
async def test_gemini_structured_output_config():
    client, models = _fake_client()
    llm = GeminiLLM(client, "gemini-3.8-flash", 0.2)
    resp = await llm.generate(LLMRequest.prompt("hi", system="be brief", json_schema={"type": "object"}))
    _, _, config = models.calls[0]
    assert config.response_mime_type == "application/json" and config.response_json_schema == {"type": "object"}
    assert config.system_instruction == "be brief"
    assert resp.usage == {"input_tokens": 7, "output_tokens": 3} and resp.model_id == "gemini-3.8-flash"


# ---------------------------------------------------------------- composition
def test_gcp_profile_uses_spanner_as_single_system_of_record():
    """gcp profile: Spanner store + colocated index + events + directory; Redis only as cache."""
    reg = Registry()
    reg._entries.update(default_registry._entries)
    built: dict[str, object] = {}
    mem = __import__("everstate.adapters.memory", fromlist=["x"])
    local = __import__("everstate.adapters.local", fromlist=["x"])

    def fake(port, name, obj_factory):
        def factory(settings, ctx):
            built[f"{port}:{name}"] = obj = obj_factory(settings)
            return obj
        reg.register(port, name)(factory)

    fake("store", "spanner", lambda s: InMemoryStore())
    fake("index", "spanner", lambda s: InMemoryVectorIndex(s.embedding.dimensions))
    fake("events", "spanner", lambda s: mem.InMemoryEventLog())
    fake("directory", "spanner", lambda s: mem.InMemoryDirectory())
    fake("cache", "redis", lambda s: mem.InMemoryCache())
    fake("embedder", "vertex", lambda s: local.HashingEmbedder(64))
    fake("llm", "gemini", lambda s: local.OfflineLLM())

    settings = Settings(profile="gcp")
    assert (settings.store, settings.index, settings.events, settings.directory, settings.cache) == (
        "spanner", "spanner", "spanner", "spanner", "redis")
    assert settings.google.spanner_search == "exact"
    rt = build_runtime(settings, registry=reg)
    assert rt.store is built["store:spanner"] and rt.index is built["index:spanner"]
    assert rt.events is built["events:spanner"] and rt.directory is built["directory:spanner"]
    assert isinstance(rt.cache, SafeCache) and rt.cache.inner is built["cache:redis"]
    assert isinstance(unwrap(rt.embedder), local.HashingEmbedder)
