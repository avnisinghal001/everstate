"""The wired set of adapters one engine runs on (built by everstate.container)."""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any, Mapping

from everstate.config import Settings, min_similarity_for
from everstate.ports import LLM, PORT_NAMES, Cache, Directory, Embedder, EventLog, MemoryStore, Researcher, VectorIndex
from everstate.registry import BuildContext

log = logging.getLogger("everstate.runtime")


@dataclass
class Runtime:
    settings: Settings
    embedder: Embedder
    llm: LLM
    store: MemoryStore
    index: VectorIndex
    cache: Cache
    events: EventLog
    directory: Directory
    researcher: Researcher
    ctx: BuildContext
    invalidation_failures: int = field(default=0)

    @property
    def min_similarity(self) -> float:
        """The relevance floor recall applies for the active embedding model."""
        return min_similarity_for(self.embedder.model_id, self.settings.recall.min_similarity)[0]

    # ------------------------------------------------------------ cache generations
    # Every write replaces the tenant's generation token; recall cache keys embed it, so all
    # cached recalls for the tenant become unreachable in O(1) without scanning keys.
    # A random token (not a counter) means an evicted or lost generation key can never roll
    # back to a value that old cached entries were stored under.
    def _gen_key(self, tenant_id: str) -> str:
        return f"gen:{tenant_id}"

    async def generation(self, tenant_id: str) -> str:
        raw = await self.cache.get(self._gen_key(tenant_id))
        if raw:
            return raw.decode()
        token = uuid.uuid4().hex
        await self.cache.set(self._gen_key(tenant_id), token.encode())
        return token

    async def bump_generation(self, tenant_id: str) -> bool:
        """Invalidate every cached recall for the tenant. Returns False if the cache could not be
        updated after retries. That is not a correctness hole: cache hits are re-validated against
        the store, so deleted, superseded or expired memories are never served; the cost is that
        memories written meanwhile can be missing from cached recalls until the entry's TTL ends."""
        key, token = self._gen_key(tenant_id), uuid.uuid4().hex.encode()
        reliable = getattr(self.cache, "set_reliably", None)
        if reliable is None:
            await self.cache.set(key, token)
            return True
        ok = await reliable(key, token)
        if not ok:
            self.invalidation_failures += 1
            log.error("recall-cache invalidation failed for tenant %s; cached recalls may omit new memories "
                      "for up to %ss", tenant_id, self.settings.recall.cache_ttl_seconds)
        return ok

    async def health(self) -> Mapping[str, Any]:
        out: dict[str, Any] = {"config": self.settings.describe()}
        for name in PORT_NAMES:
            component = getattr(self, name)
            probe = getattr(component, "health", None)
            try:
                out[name] = dict(await probe()) if probe else {"ok": True, "type": type(component).__name__}
            except Exception as exc:  # pragma: no cover - surfaced to operators
                out[name] = {"ok": False, "error": str(exc)}
        out["ok"] = all(v.get("ok", True) for k, v in out.items() if isinstance(v, dict) and k != "config")
        out["ephemeral"] = self.settings.ephemeral_ports()
        out["cache_invalidation_failures"] = self.invalidation_failures
        return out

    async def aclose(self) -> None:
        await self.ctx.aclose()


def dumps(data: Any) -> bytes:
    return json.dumps(data, separators=(",", ":"), default=str).encode()
