"""Typed settings with deployment profiles.

Pick a profile, then override any single choice:

    EVERSTATE_PROFILE=gcp            # spanner + vertex, Redis as cache
    EVERSTATE_EMBEDDER=vertex        # override one port
    EVERSTATE_REDIS_URL=redis://10.0.0.3:6379/0

Profiles
--------
local  everything in-process; deterministic offline embedder + LLM (tests, laptops).
       Not durable: refused on Cloud Run unless EVERSTATE_ALLOW_EPHEMERAL=true.
redis  Redis 8 / Memorystore serves everything: store, vector index, cache, event stream,
       directory. Durable only as far as the Redis persistence configuration is.
gcp    Spanner is the single system of record (memories with colocated exact KNN, events,
       directory); Vertex AI for embeddings and Gemini; Redis/Memorystore as a cache only.
"""

from __future__ import annotations

import os
from typing import Any, Literal, Mapping

from pydantic import BaseModel, Field

from everstate.domain import ConfigurationError
from everstate.ports import PORT_NAMES

Profile = Literal["local", "redis", "gcp"]

PROFILE_DEFAULTS: dict[str, dict[str, str]] = {
    "local": {"store": "memory", "index": "memory", "cache": "memory", "events": "memory", "directory": "memory",
              "embedder": "hashing", "llm": "offline", "researcher": "none"},
    "redis": {"store": "redis", "index": "redis", "cache": "redis", "events": "redis", "directory": "redis",
              "embedder": "hashing", "llm": "offline", "researcher": "none"},
    "gcp":   {"store": "spanner", "index": "spanner", "cache": "redis", "events": "spanner", "directory": "spanner",
              "embedder": "vertex", "llm": "gemini", "researcher": "none"},
}

# Three different reasons an adapter must not serve production traffic by accident (audit OPS-01).
# They are reported separately because they mean different things to an operator:
#   NON_DURABLE    data lives in process memory and is lost on restart
#   PROCESS_LOCAL  not shared between instances, but holds no data (a cache)
#   STAND_IN       not a real model: output quality, not data, is affected
NON_DURABLE = {"store": {"memory"}, "index": {"memory"}, "events": {"memory"}, "directory": {"memory"}}
PROCESS_LOCAL = {"cache": {"memory"}}
STAND_IN = {"embedder": {"hashing"}, "llm": {"offline"}}
EPHEMERAL = {**NON_DURABLE, **PROCESS_LOCAL, **STAND_IN}


class EmbeddingSettings(BaseModel):
    # Empty model = provider default: vertex -> gemini-embedding-001, ollama -> embeddinggemma,
    # hashing -> hashing-v1, openai_compatible -> text-embedding-3-small.
    model: str = ""
    dimensions: int = 768               # Gemini embeddings + EmbeddingGemma are MRL-trained: 768 is a valid cut
    batch_size: int = 64
    base_url: str | None = None         # ollama: http://localhost:11434
    timeout_seconds: float = 30.0


class LLMSettings(BaseModel):
    # Required for the gemini / openai_compatible adapters: no default, because a model id that
    # does not exist in the caller's Vertex AI location only fails at request time.
    model: str = ""
    temperature: float = 0.2
    base_url: str | None = None         # openai_compatible: e.g. http://127.0.0.1:18080/v1
    api_key: str | None = None
    timeout_seconds: float = 60.0
    retries: int = 2                    # extra attempts on timeouts / 429 / 5xx, with jittered backoff


class RedisSettings(BaseModel):
    url: str = "redis://localhost:6379/0"
    cluster: bool = False               # Memorystore for Redis Cluster / Valkey cluster mode
    key_prefix: str = "es"
    # auto: Query Engine (FT.*) if present — Redis Stack, Memorystore for Valkey/Redis Cluster —
    # else Redis 8 core Vector Sets (VADD/VSIM).
    vector_backend: Literal["auto", "query_engine", "vectorset"] = "auto"
    vectorset_quant: Literal["NOQUANT", "Q8", "BIN"] = "Q8"
    index_algorithm: Literal["HNSW", "FLAT"] = "HNSW"
    hnsw_m: int = 16
    hnsw_ef_construction: int = 200
    hnsw_ef_runtime: int = 200          # measured: 98.5% top-5 agreement with exact search at 1k
    stream_maxlen: int = 200_000
    socket_timeout_seconds: float = 5.0


class GoogleSettings(BaseModel):
    project: str | None = None
    location: str = "global"            # Gemini / embeddings endpoint location
    spanner_instance: str = "everstate-spanner"
    spanner_database: str = "everstate_memory"
    spanner_table: str = "EverstateMemories"
    spanner_events_table: str = "EverstateEvents"
    spanner_directory_table: str = "EverstateDirectory"
    spanner_vector_index: str = "EverstateMemoriesByEmbedding"
    # exact: COSINE_DISTANCE over the caller's scopes via the covering ByScope index (any edition,
    #        strongly consistent). ann: APPROX_COSINE_DISTANCE vector index (Enterprise edition).
    spanner_search: Literal["ann", "exact"] = "exact"
    spanner_num_leaves_to_search: int = 16


class VectorDBSettings(BaseModel):
    """Managed vector databases (used when EVERSTATE_INDEX=qdrant|pinecone)."""

    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: str | None = None
    qdrant_collection: str = "everstate_memories"
    pinecone_host: str | None = None        # index host, e.g. https://everstate-abc123.svc.aped-1234.pinecone.io
    pinecone_api_key: str | None = None
    pinecone_api_version: str = "2025-04"
    timeout_seconds: float = 10.0


# Relevance floors (minimum cosine similarity for a memory to be recalled), per embedding model
# family. Similarity scales differ widely between models, so no single global floor works: for
# EmbeddingGemma the old global 0.1 sat below the best match of every unanswerable question, so
# recall always returned k memories. Each entry is the threshold that maximises Youden's J
# (answers kept + unanswerable questions left empty) on the benchmark's positive and negative
# questions: `python -m benchmarks.run --suites relevance --embedders ollama` prints it.
# A model without an entry uses DEFAULT_MIN_SIMILARITY, which filters only near-orthogonal noise;
# calibrate it the same way and set EVERSTATE_RECALL_MIN_SIMILARITY (an explicit value always wins).
CALIBRATED_MIN_SIMILARITY: dict[str, float] = {
    # 2026-12-26. Calibration (67 relevant pairs, 56 unanswerable): Youden-optimal at 0.32-0.34 (J 0.565 /
    # 0.568, a tie; the lower floor keeps answers). Held-out set, never used to choose: 56% of relevant
    # memories found (every direct one, half of the indirect ones), 82-86% of unanswerable questions
    # empty; 0.1 found 75-94% but left 4% empty. Indirect answers score ~0.2, where 72-81% of
    # unanswerable questions also have a match, so no similarity floor recovers them (docs/PROGRESS.md).
    "embeddinggemma": 0.32,
}
DEFAULT_MIN_SIMILARITY = 0.1


def min_similarity_for(model_id: str, configured: float | None = None) -> tuple[float, str]:
    """(floor, source) for an embedding model: the configured value, else its calibrated floor,
    else the permissive default. Model ids match by family: `embeddinggemma:latest` -> `embeddinggemma`."""
    if configured is not None:
        return configured, "configured"
    family = model_id.split(":", 1)[0].strip().lower()
    if family in CALIBRATED_MIN_SIMILARITY:
        return CALIBRATED_MIN_SIMILARITY[family], "calibrated"
    return DEFAULT_MIN_SIMILARITY, "default (uncalibrated)"


class RecallSettings(BaseModel):
    k: int = 8
    candidate_multiplier: int = 4       # fetch k * m candidates before re-scoring/arbitration
    min_similarity: float | None = None  # cosine floor; None = calibrated per model (min_similarity_for)
    w_similarity: float = 0.75
    w_recency: float = 0.15
    w_confidence: float = 0.10
    w_utility: float = 0.20             # learned from feedback; neutral prior contributes 0
    half_life_days: float = 30.0
    session_ttl_seconds: int = 24 * 3600
    cache_ttl_seconds: int = 60
    embedding_cache_ttl_seconds: int = 7 * 24 * 3600


class RetentionSettings(BaseModel):
    observation_days: float = 30.0      # raw chat/tool activity; 0 = keep until deleted
    consolidation_event_limit: int = 2000   # events per session read by one consolidation run


class Settings(BaseModel):
    profile: Profile = "local"
    store: str = ""
    index: str = ""
    cache: str = ""
    events: str = ""
    directory: str = ""
    embedder: str = ""
    llm: str = ""
    researcher: str = ""
    allow_ephemeral: bool = False       # permit in-process adapters on Cloud Run (demos only)
    embedding: EmbeddingSettings = Field(default_factory=EmbeddingSettings)
    llm_settings: LLMSettings = Field(default_factory=LLMSettings)
    redis: RedisSettings = Field(default_factory=RedisSettings)
    google: GoogleSettings = Field(default_factory=GoogleSettings)
    vectordb: VectorDBSettings = Field(default_factory=VectorDBSettings)
    recall: RecallSettings = Field(default_factory=RecallSettings)
    retention: RetentionSettings = Field(default_factory=RetentionSettings)

    def model_post_init(self, _: Any) -> None:
        defaults = PROFILE_DEFAULTS.get(self.profile)
        if defaults is None:
            raise ConfigurationError(f"unknown profile {self.profile!r}")
        for name, value in defaults.items():
            if not getattr(self, name):
                setattr(self, name, value)

    def describe(self) -> dict[str, str]:
        return {p: getattr(self, p) for p in ("profile", *PORT_NAMES)}

    def _ports_in(self, table: Mapping[str, set[str]]) -> dict[str, str]:
        return {p: getattr(self, p) for p, names in table.items() if getattr(self, p) in names}

    def ephemeral_ports(self) -> dict[str, str]:
        """Ports configured with an in-process or stand-in adapter (refused on Cloud Run)."""
        return self._ports_in(EPHEMERAL)

    def non_durable_ports(self) -> dict[str, str]:
        """Ports whose data is lost when the process restarts."""
        return self._ports_in(NON_DURABLE)

    def stand_in_ports(self) -> dict[str, str]:
        """Model ports served by a stand-in (rule-based LLM, hashing embedder)."""
        return self._ports_in(STAND_IN)

    def check_deployable(self, env: Mapping[str, str] | None = None) -> None:
        """Refuse to serve production traffic from adapters that silently lose data (OPS-01).

        Cloud Run sets K_SERVICE. Opt out only for throwaway demos with EVERSTATE_ALLOW_EPHEMERAL=true.
        """
        env = os.environ if env is None else env
        if not env.get("K_SERVICE") or self.allow_ephemeral:
            return
        bad = self.ephemeral_ports()
        if bad:
            raise ConfigurationError(
                f"refusing to start on Cloud Run with non-durable or stand-in adapters {bad}; "
                "set EVERSTATE_PROFILE=gcp (or redis) or EVERSTATE_ALLOW_EPHEMERAL=true for a throwaway demo")

    # ------------------------------------------------------------------ env loading
    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env

        def get(name: str, default: Any = None) -> Any:
            return env.get(f"EVERSTATE_{name}", default)

        def section(model: type[BaseModel], prefix: str, aliases: Mapping[str, str] = {}) -> dict[str, Any]:
            out: dict[str, Any] = {}
            for field_name in model.model_fields:
                raw = get(f"{prefix}{field_name.upper()}")
                if raw is None and field_name in aliases:
                    raw = env.get(aliases[field_name])
                if raw is not None and raw != "":
                    out[field_name] = raw
            return out

        return cls(
            profile=get("PROFILE", "local"),
            store=get("STORE", ""),
            index=get("INDEX", ""),
            cache=get("CACHE", ""),
            events=get("EVENTS", ""),
            directory=get("DIRECTORY", ""),
            embedder=get("EMBEDDER", ""),
            llm=get("LLM", ""),
            researcher=get("RESEARCHER", ""),
            allow_ephemeral=str(get("ALLOW_EPHEMERAL", "false")).strip().lower() in ("1", "true", "yes"),
            embedding=EmbeddingSettings(**section(EmbeddingSettings, "EMBED_")),
            llm_settings=LLMSettings(**section(
                LLMSettings, "LLM_",
                {"model": "EVERSTATE_CHAT_MODEL", "base_url": "OPENAI_BASE_URL", "api_key": "OPENAI_API_KEY"},
            )),
            redis=RedisSettings(**section(RedisSettings, "REDIS_")),
            google=GoogleSettings(**section(
                GoogleSettings, "GOOGLE_",
                {"project": "GOOGLE_CLOUD_PROJECT",
                 "spanner_instance": "SPANNER_INSTANCE", "spanner_database": "SPANNER_DATABASE"},
            )),
            vectordb=VectorDBSettings(**section(
                VectorDBSettings, "",
                {"qdrant_api_key": "QDRANT_API_KEY", "pinecone_api_key": "PINECONE_API_KEY"},
            )),
            recall=RecallSettings(**section(RecallSettings, "RECALL_")),
            retention=RetentionSettings(**section(RetentionSettings, "RETENTION_")),
        )
