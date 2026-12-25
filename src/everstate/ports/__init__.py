"""Ports: the only contracts the engine depends on.

Every backend (in-memory, Redis/Memorystore, Spanner, Vertex AI, Ollama, Qdrant, Pinecone,
OpenAI-compatible…) implements one or more of these Protocols. The engine and pipelines
never import a cloud SDK; swapping infrastructure is a configuration change.

All I/O methods are async. Adapters wrapping sync SDKs run them in a worker thread.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping, Protocol, Sequence, runtime_checkable

from everstate.domain import Event, Hit, Memory, MemoryKind, MemoryStatus, Scope, Vector, VersionedWrite

# The configurable ports, in the order configuration is shown (Settings.describe, /api/v2/describe,
# the dashboard's System page). The single source of truth for settings, registry and runtime.
PORT_NAMES: tuple[str, ...] = ("store", "index", "cache", "events", "directory", "embedder", "llm", "researcher")


# --------------------------------------------------------------------------- lifecycle
@runtime_checkable
class Component(Protocol):
    """Optional lifecycle hooks. Adapters may implement any subset."""

    async def health(self) -> Mapping[str, Any]: ...
    async def aclose(self) -> None: ...


# --------------------------------------------------------------------------- embeddings
class EmbedTask(str, Enum):
    DOCUMENT = "document"   # text being stored
    QUERY = "query"         # text being searched for


@runtime_checkable
class Embedder(Protocol):
    model_id: str
    dimensions: int

    async def embed(self, texts: Sequence[str], *, task: EmbedTask = EmbedTask.DOCUMENT) -> list[Vector]: ...


# --------------------------------------------------------------------------- LLMs
@dataclass(frozen=True, slots=True)
class Message:
    role: str      # "system" | "user" | "assistant"
    content: str


@dataclass(frozen=True, slots=True)
class LLMRequest:
    messages: Sequence[Message]
    system: str | None = None
    temperature: float = 0.2
    max_output_tokens: int = 1024
    json_schema: Mapping[str, Any] | None = None   # ask for structured JSON output
    model: str | None = None                       # override the adapter default
    metadata: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def prompt(cls, text: str, **kwargs: Any) -> "LLMRequest":
        return cls(messages=(Message("user", text),), **kwargs)


@dataclass(frozen=True, slots=True)
class LLMResponse:
    text: str
    model_id: str
    usage: Mapping[str, int] = field(default_factory=dict)
    finish_reason: str | None = None


@runtime_checkable
class LLM(Protocol):
    model_id: str

    async def generate(self, request: LLMRequest) -> LLMResponse: ...


# --------------------------------------------------------------------------- research
@dataclass(frozen=True, slots=True)
class Finding:
    """One sourced claim from outside the memory store."""

    claim: str
    source_url: str
    source_title: str = ""
    confidence: float = 0.6


@runtime_checkable
class Researcher(Protocol):
    """Looks things up outside memory (web, intranet, docs) when recall comes back empty.

    Findings are never written as ACTIVE memory: the engine turns them into PROPOSED
    memories with the source URL as provenance, subject to the normal promotion gate.
    """

    model_id: str

    async def research(self, question: str, *, max_findings: int = 5) -> list[Finding]: ...


# --------------------------------------------------------------------------- storage
@runtime_checkable
class MemoryStore(Protocol):
    """System of record for memories (tenant-partitioned).

    Concurrency contract
      write_versioned  atomically reads the ACTIVE rows for (tenant, scope, key), applies
                       `everstate.domain.plan_versioned_write` and writes the result. Two
                       concurrent writers of the same key leave exactly one ACTIVE row.
      update_many      atomic read-modify-write of rows by id (feedback counters, rejection).
                       `fn` returns the replacement row or None to leave the row unchanged.
    `put`/`put_many` are unconditional upserts for imports and tests; the engine's write path
    goes through `write_versioned`.
    """

    async def put(self, memory: Memory) -> None: ...
    async def put_many(self, memories: Sequence[Memory]) -> None: ...
    async def write_versioned(self, memory: Memory, *, expect: MemoryStatus | None = None) -> VersionedWrite: ...
    async def update_many(self, tenant_id: str, ids: Sequence[str],
                          fn: Callable[[Memory], Memory | None]) -> list[Memory]: ...
    async def get_many(self, tenant_id: str, ids: Sequence[str]) -> list[Memory]: ...
    async def find(
        self,
        tenant_id: str,
        *,
        scopes: Sequence[Scope] | None = None,
        statuses: Sequence[MemoryStatus] | None = None,
        kinds: Sequence[MemoryKind] | None = None,
        key: str | None = None,
        limit: int = 100,
    ) -> list[Memory]: ...
    async def delete(self, tenant_id: str, ids: Sequence[str]) -> int: ...


@dataclass(frozen=True, slots=True)
class IndexEntry:
    memory_id: str
    vector: Vector
    scope_key: str
    kind: str
    expires_at: float | None = None   # session working memory: drop from the index on expiry


@runtime_checkable
class VectorIndex(Protocol):
    """Approximate or exact nearest-neighbour search over memory embeddings.

    `colocated` is True when vectors live inside the MemoryStore rows (e.g. Spanner,
    Firestore), in which case `upsert`/`delete` are no-ops.
    """

    dimensions: int
    colocated: bool

    async def ensure(self) -> None: ...
    async def upsert(self, tenant_id: str, entries: Sequence[IndexEntry]) -> None: ...
    async def delete(self, tenant_id: str, ids: Sequence[str]) -> int: ...
    async def search(
        self,
        tenant_id: str,
        vector: Vector,
        *,
        k: int,
        scope_keys: Sequence[str] | None = None,
        kinds: Sequence[str] | None = None,
    ) -> list[Hit]: ...


# --------------------------------------------------------------------------- cache
@runtime_checkable
class Cache(Protocol):
    """Best-effort cache. Callers treat it as optional: the runtime wraps it so a failing cache
    degrades to misses instead of failing requests."""

    async def get(self, key: str) -> bytes | None: ...
    async def get_many(self, keys: Sequence[str]) -> list[bytes | None]: ...
    async def set(self, key: str, value: bytes, *, ttl_seconds: int | None = None) -> None: ...
    async def delete(self, *keys: str) -> int: ...
    async def incr(self, key: str) -> int: ...


# --------------------------------------------------------------------------- events
@runtime_checkable
class EventLog(Protocol):
    """Append-only activity log, tenant-partitioned.

    read() returns matching, unexpired events in (ts, id) order: chronological, with ties on
    equal timestamps broken by id so the order is total and stable across calls. When more
    than `limit` match, `newest=False` keeps the first `limit` in that order (for incremental
    processing) and `newest=True` keeps the last `limit` (for "recent activity" views), still
    returned in ascending order. `since_ts` is exclusive. delete() removes events by id and
    returns how many existed.
    """

    async def append(self, event: Event) -> None: ...
    async def read(
        self,
        tenant_id: str,
        *,
        kinds: Sequence[str] | None = None,
        since_ts: float | None = None,
        session_id: str | None = None,
        actor: str | None = None,
        limit: int = 1000,
        newest: bool = False,
    ) -> list[Event]: ...
    async def delete(self, tenant_id: str, ids: Sequence[str]) -> int: ...


# --------------------------------------------------------------------------- directory
@runtime_checkable
class Directory(Protocol):
    """Small JSON document store for coordination facts: teams, agents and API keys (who may do
    what) and consolidation checkpoints (what was processed, who is processing it).

    `update` is an atomic read-modify-write: `fn` receives the current document (or None) and
    returns the new one, or None to delete it.
    """

    async def get(self, tenant_id: str, kind: str, ident: str) -> dict[str, Any] | None: ...
    async def list(self, tenant_id: str, kind: str, *, limit: int = 1000) -> list[dict[str, Any]]: ...
    async def put(self, tenant_id: str, kind: str, ident: str, doc: Mapping[str, Any]) -> None: ...
    async def update(self, tenant_id: str, kind: str, ident: str,
                     fn: Callable[[dict[str, Any] | None], Mapping[str, Any] | None]) -> dict[str, Any] | None: ...
    async def delete(self, tenant_id: str, kind: str, ident: str) -> bool: ...


__all__ = [
    "PORT_NAMES", "Cache", "Component", "Directory", "EmbedTask", "Embedder", "EventLog", "Finding", "IndexEntry", "LLM", "LLMRequest",
    "LLMResponse", "MemoryStore", "Message", "Researcher", "VectorIndex",
]
