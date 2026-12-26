"""Regression tests for the issues found in manual testing with Redis and Ollama EmbeddingGemma:
honest cache-hit timings, retry-safe imports with partial results, and durability reporting that
does not confuse a stand-in LLM with data loss. Relevance filtering is covered in test_relevance.py."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest

from everstate import MemoryService, Scope, ServiceConfig, Settings, principal_for
from everstate.domain import AdapterUnavailable

from .conftest import ACTOR, TENANT

USER = Scope.parse("user:ada")
PIPELINE = {"embed_query", "vector_search", "hydrate", "score", "arbitrate", "top_k"}


# ---------------------------------------------------------------- cache timings
async def _slow_validation(es, delay: float):
    real = es.rt.store.get_many

    async def slow(tenant_id, ids):
        await asyncio.sleep(delay)
        return await real(tenant_id, ids)

    return patch.object(es.rt.store, "get_many", side_effect=slow)


@pytest.mark.asyncio
async def test_cache_hit_reports_its_own_work_including_validation(es):
    await es.remember(TENANT, ACTOR, scope=USER, key="pet", content="Ada has a grey cat named Pixel.")
    first = await es.recall(TENANT, "grey cat Pixel", scopes=[USER])
    assert not first.cache_hit
    with await _slow_validation(es, 0.05):
        hit = await es.recall(TENANT, "grey cat Pixel", scopes=[USER])
    assert hit.cache_hit
    stages = hit.trace["stages_ms"]
    assert set(stages) == {"cache_lookup", "cache_validate"}          # no historical pipeline timings
    assert not PIPELINE & set(hit.trace["stages_ms"]) and "candidates" not in hit.trace
    assert stages["cache_validate"] >= 50 and hit.latency_ms >= 50     # validation is part of the total
    assert hit.latency_ms >= sum(stages.values()) - 0.01
    assert hit.trace["validated"] == 1


@pytest.mark.asyncio
async def test_computed_recall_trace_accounts_for_the_cache_round_trips(es):
    await es.remember(TENANT, ACTOR, scope=USER, key="pet", content="Ada has a grey cat named Pixel.")
    miss = await es.recall(TENANT, "grey cat Pixel", scopes=[USER])
    stages = miss.trace["stages_ms"]
    assert {"cache_lookup", "cache_store"} | PIPELINE == set(stages)
    assert miss.latency_ms >= sum(stages.values()) - 0.01
    uncached = await es.recall(TENANT, "grey cat Pixel", scopes=[USER], use_cache=False)
    assert set(uncached.trace["stages_ms"]) == PIPELINE


@pytest.mark.asyncio
async def test_an_invalid_cache_hit_is_timed_as_a_recompute(es):
    row = await es.remember(TENANT, ACTOR, scope=USER, key="pet", content="Ada has a grey cat named Pixel.")
    await es.recall(TENANT, "grey cat Pixel", scopes=[USER])

    async def lost_bump(tenant_id):
        return False

    with patch.object(es.rt, "bump_generation", side_effect=lost_bump):
        await es.forget(TENANT, ACTOR, [row.id])
    again = await es.recall(TENANT, "grey cat Pixel", scopes=[USER])
    assert not again.cache_hit and not again.memories
    assert {"cache_lookup", "cache_validate"} <= set(again.trace["stages_ms"])   # the rejected hit is counted
    assert PIPELINE <= set(again.trace["stages_ms"])


# ---------------------------------------------------------------- imports
def _svc(es, email="ada@acme.com", admins=()):
    return MemoryService(es, principal_for(email, org_domains=["acme.com"], admins=admins),
                         ServiceConfig(org_domains=frozenset({"acme.com"})))


FILE = [
    {"scope": "user", "key": "editor", "content": "I use Zed.", "kind": "preference"},
    {"scope": "user", "key": "pet", "content": "I have a grey cat named Pixel."},
    {"scope": "org", "key": "tone", "content": "Use a formal tone.", "kind": "preference"},   # proposal
    {"scope": "user", "key": "bad", "content": "x", "kind": "nonsense"},
    {"scope": "user", "key": "", "content": "no key"},
    {"scope": "team", "scope_id": "ghost", "key": "k", "content": "not a member"},
    "not an object",
]


@pytest.mark.asyncio
async def test_import_reports_each_item_and_is_safe_to_retry(es):
    ada = _svc(es)
    first = await ada.import_memories(FILE)
    assert (first["active"], first["proposed"], first["unchanged"], first["stopped"]) == (2, 1, 0, None)
    assert [e["index"] for e in first["errors"]] == [3, 4, 5, 6]
    assert "unknown kind" in first["errors"][0]["error"]
    stored = await ada.memories(statuses=None)
    again = await ada.import_memories(FILE)
    assert (again["active"], again["proposed"], again["unchanged"]) == (0, 0, 3)
    assert len(await ada.memories(statuses=None)) == len(stored)       # nothing written twice
    assert len(await ada.proposals()) == 1                              # the proposal is not queued twice


@pytest.mark.asyncio
async def test_an_infrastructure_failure_stops_the_import_and_a_retry_completes_it(es):
    ada = _svc(es)
    items = [{"key": f"fact{i}", "content": f"Fact number {i} about Ada."} for i in range(5)]
    real, calls = es.rt.embedder.embed, []

    async def flaky(texts, *, task):
        calls.append(texts)
        if len(calls) == 3:
            raise AdapterUnavailable("embedder down")
        return await real(texts, task=task)

    with patch.object(es.rt.embedder, "embed", side_effect=flaky):
        partial = await ada.import_memories(items)
    assert partial["active"] == 2 and partial["stopped"]["index"] == 2
    assert "embedder down" in partial["stopped"]["error"]
    retry = await ada.import_memories(items)
    assert (retry["active"], retry["unchanged"], retry["stopped"]) == (3, 2, None)
    assert len(await ada.memories()) == 5


@pytest.mark.asyncio
async def test_transcript_import_retry_does_not_duplicate_turns(es):
    ada = _svc(es)
    text = "user: My name is Ada.\nassistant: Hi Ada.\nuser: I prefer tea.\nassistant: Noted."
    real, seen = ada.observe, []

    async def fails_on_third(*args, **kwargs):
        seen.append(1)
        if len(seen) == 3:
            raise AdapterUnavailable("event log down")
        return await real(*args, **kwargs)

    with patch.object(ada, "observe", side_effect=fails_on_third), pytest.raises(AdapterUnavailable):
        await ada.import_transcript(session="imp", content=text)
    assert len(await ada.session_events("imp")) == 2
    assert await ada.import_transcript(session="imp", content=text) == (4, "text")
    assert await ada.import_transcript(session="imp", content=text) == (4, "text")   # repeat: no-op
    events = await ada.session_events("imp")
    assert [e.payload["text"] for e in events] == ["My name is Ada.", "Hi Ada.", "I prefer tea.", "Noted."]


def test_import_api_reports_invalid_items_instead_of_rejecting_the_file(tmp_path):
    from .test_api import login
    from everstate.api import create_app
    from everstate.api.auth import AuthConfig

    settings = Settings(profile="local")
    settings.embedding.dimensions = 256
    (tmp_path / "index.html").write_text("<!doctype html>")
    app = create_app(settings=settings, auth=AuthConfig(allowed_emails="acme.com", org_domains=frozenset({"acme.com"})),
                     web_dist=tmp_path)
    ada = login(app, "ada@acme.com")
    r = ada.post("/api/v2/import", json={"memories": [{"key": "a", "content": "Valid."}, {"key": "b"}]})
    assert r.status_code == 200, r.text
    assert r.json() == {"active": 1, "proposed": 0, "unchanged": 0, "replaced_in_file": 0, "stopped": None,
                        "errors": [{"index": 1, "error": "content must be a non-empty string (at most 4000 characters)"}]}


# ---------------------------------------------------------------- durability reporting
def test_offline_llm_on_redis_is_a_stand_in_not_data_loss():
    s = Settings(profile="redis", llm="offline", embedder="ollama")
    assert s.non_durable_ports() == {}
    assert s.stand_in_ports() == {"llm": "offline"}
    assert s.ephemeral_ports() == {"llm": "offline"}                  # still refused on Cloud Run
    local = Settings(profile="local")
    assert set(local.non_durable_ports()) == {"store", "index", "events", "directory"}
    assert "cache" not in local.non_durable_ports() and "cache" in local.ephemeral_ports()
    with pytest.raises(Exception, match="refusing to start"):
        s.check_deployable({"K_SERVICE": "everstate"})


class _FakeRedis:
    def __init__(self, aof: int, save: str | None):
        self.aof, self.save = aof, save

    async def info(self, section):
        return {"aof_enabled": self.aof}

    async def config_get(self, name):
        if self.save is None:
            raise PermissionError("unknown command 'CONFIG'")
        return {"save": self.save}


@pytest.mark.asyncio
@pytest.mark.parametrize(("aof", "save", "durable"), [
    (1, "", True), (0, "3600 1 300 100", True), (0, "", False), (0, None, None), (1, None, True),
])
async def test_redis_persistence_is_reported_from_the_server(aof, save, durable):
    from everstate.adapters.redis.store import persistence

    assert (await persistence(_FakeRedis(aof, save)))["durable"] is durable


@pytest.mark.asyncio
async def test_redis_health_reports_persistence(es):
    store = (await es.health())["store"]
    if es.rt.settings.store != "redis":
        assert "persistence" not in store
        return
    assert set(store["persistence"]) == {"aof", "rdb_save", "durable"}


# ---------------------------------------------------------------- embedding timeouts
class _SlowEmbedder:
    model_id, dimensions = "slow", 4

    def __init__(self, seconds_per_text: float):
        self.per_text, self.calls = seconds_per_text, 0

    async def embed(self, texts, *, task=None):
        self.calls += 1
        await asyncio.sleep(self.per_text * len(texts))
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]


@pytest.mark.asyncio
async def test_a_large_chunk_is_not_cancelled_by_a_timeout_sized_for_one_text():
    from everstate.serving import ResilientEmbedder

    inner = _SlowEmbedder(0.03)                      # 8 texts = 0.24 s, well over the 0.1 s single-text budget
    embedder = ResilientEmbedder(inner, timeout=0.1, retries=0, batch_size=8)
    assert len(await embedder.embed([f"t{i}" for i in range(8)])) == 8
    assert inner.calls == 1                           # no timeout, no retry
    assert embedder.timeout_for(1) == 0.1 and embedder.timeout_for(8) > 0.24


@pytest.mark.asyncio
async def test_a_single_hung_text_still_times_out_quickly():
    from everstate.serving import ResilientEmbedder

    embedder = ResilientEmbedder(_SlowEmbedder(0.5), timeout=0.05, retries=0)
    with pytest.raises(asyncio.TimeoutError):
        await embedder.embed(["one"])


# ---------------------------------------------------------------- relevance floor resolution
def test_relevance_floor_is_calibrated_per_model_and_overridable():
    from everstate.config import DEFAULT_MIN_SIMILARITY, min_similarity_for

    assert min_similarity_for("embeddinggemma") == (0.32, "calibrated")
    assert min_similarity_for("embeddinggemma:latest")[0] == 0.32        # family match
    assert min_similarity_for("gemini-embedding-001") == (DEFAULT_MIN_SIMILARITY, "default (uncalibrated)")
    assert min_similarity_for("embeddinggemma", 0.5) == (0.5, "configured")
    assert min_similarity_for("hashing-v1", 0.0) == (0.0, "configured")  # an explicit 0 is honoured
    assert Settings.from_env({"EVERSTATE_RECALL_MIN_SIMILARITY": "0.4"}).recall.min_similarity == 0.4
    assert Settings.from_env({}).recall.min_similarity is None


@pytest.mark.asyncio
async def test_the_floor_filters_unrelated_memories_and_the_query_can_only_raise_it(es):
    await es.remember(TENANT, ACTOR, scope=USER, key="pet", content="Ada has a grey cat named Pixel.")
    es.rt.settings.recall.min_similarity = 0.99
    assert not (await es.recall(TENANT, "grey cat Pixel", scopes=[USER], use_cache=False)).memories
    es.rt.settings.recall.min_similarity = 0.0
    assert (await es.recall(TENANT, "grey cat Pixel", scopes=[USER], use_cache=False)).memories
    assert not (await es.recall(TENANT, "grey cat Pixel", scopes=[USER], use_cache=False, min_similarity=0.99)).memories
    assert es.describe()["recall_weights"]["min_similarity_source"] == "configured"
