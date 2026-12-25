"""The wired set of adapters one engine runs on (built by everstate.container)."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any, Mapping

from everstate.config import Settings
from everstate.ports import LLM, Cache, Directory, Embedder, EventLog, MemoryStore, Researcher, VectorIndex
from everstate.registry import BuildContext

COMPONENTS = ("embedder", "llm", "store", "index", "cache", "events", "directory", "researcher")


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

    async def bump_generation(self, tenant_id: str) -> None:
        await self.cache.set(self._gen_key(tenant_id), uuid.uuid4().hex.encode())

    async def health(self) -> Mapping[str, Any]:
        out: dict[str, Any] = {"config": self.settings.describe()}
        for name in COMPONENTS:
            component = getattr(self, name)
            probe = getattr(component, "health", None)
            try:
                out[name] = dict(await probe()) if probe else {"ok": True, "type": type(component).__name__}
            except Exception as exc:  # pragma: no cover - surfaced to operators
                out[name] = {"ok": False, "error": str(exc)}
        out["ok"] = all(v.get("ok", True) for k, v in out.items() if isinstance(v, dict) and k != "config")
        out["ephemeral"] = self.settings.ephemeral_ports()
        return out

    async def aclose(self) -> None:
        await self.ctx.aclose()


def dumps(data: Any) -> bytes:
    return json.dumps(data, separators=(",", ":"), default=str).encode()
