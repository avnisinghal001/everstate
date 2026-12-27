"""Serving-path wrappers applied by the composition root (everstate.container).

SafeCache        the cache is an optimisation: any cache error is logged and degrades to a
                 miss (reads) or a no-op (writes), so a Redis blip never fails a request.
CachedEmbedder   memoises embeddings by (model, dims, task, sha256(text)) with one batched
                 read per call; `forget(texts)` drops entries when their memory is deleted.
ResilientLLM /   per-call timeout plus bounded retries with jittered exponential backoff on
ResilientEmbedder  transient failures (timeouts, connection errors, 429, 5xx).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import random
from typing import Any, Awaitable, Callable, Mapping, Sequence, TypeVar

from everstate.domain import LLMError
from everstate.ports import Cache, EmbedTask, Embedder, LLM, LLMRequest, LLMResponse
from everstate.vectors import embed_timeout, from_float32_bytes, to_float32_bytes

log = logging.getLogger("everstate.serving")
T = TypeVar("T")

_TRANSIENT_MARKERS = ("429", "500", "502", "503", "504", "unavailable", "resource exhausted", "resource_exhausted",
                      "deadline", "timed out", "timeout", "temporarily", "rate limit", "connection reset")


def is_transient(exc: BaseException) -> bool:
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError, ConnectionError)):
        return True
    text = f"{type(exc).__name__} {exc}".lower()
    return any(marker in text for marker in _TRANSIENT_MARKERS)


async def call_with_retries(fn: Callable[[], Awaitable[T]], *, timeout: float, retries: int,
                            base_delay: float = 0.5, what: str = "call") -> T:
    """Run `fn` with a timeout; retry transient failures `retries` times with full jitter."""
    attempt = 0
    while True:
        try:
            return await asyncio.wait_for(fn(), timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - classified below
            if attempt >= retries or not is_transient(exc):
                raise
            delay = random.uniform(0, base_delay * (2 ** attempt))
            log.warning("%s failed (%s); retry %d/%d in %.2fs", what, exc, attempt + 1, retries, delay)
            attempt += 1
            await asyncio.sleep(delay)


class SafeCache:
    def __init__(self, inner: Cache) -> None:
        self.inner = inner
        self.errors = 0

    def _failed(self, op: str, exc: Exception) -> None:
        self.errors += 1
        log.warning("cache %s failed, continuing without cache: %s", op, exc)

    async def get(self, key: str) -> bytes | None:
        try:
            return await self.inner.get(key)
        except Exception as exc:  # noqa: BLE001
            self._failed("get", exc)
            return None

    async def get_many(self, keys: Sequence[str]) -> list[bytes | None]:
        if not keys:
            return []
        try:
            return list(await self.inner.get_many(keys))
        except Exception as exc:  # noqa: BLE001
            self._failed("get_many", exc)
            return [None] * len(keys)

    async def set(self, key: str, value: bytes, *, ttl_seconds: int | None = None) -> None:
        try:
            await self.inner.set(key, value, ttl_seconds=ttl_seconds)
        except Exception as exc:  # noqa: BLE001
            self._failed("set", exc)

    async def set_reliably(self, key: str, value: bytes, *, attempts: int = 3) -> bool:
        """For writes whose loss matters (cache invalidation): retry briefly, report the outcome."""
        for attempt in range(attempts):
            try:
                await self.inner.set(key, value)
                return True
            except Exception as exc:  # noqa: BLE001
                self._failed("set", exc)
                if attempt + 1 < attempts:
                    await asyncio.sleep(0.05 * (attempt + 1))
        return False

    async def delete_reliably(self, *keys: str, attempts: int = 3) -> int | None:
        """For deletes whose loss matters (removing deleted content's vectors): retry briefly,
        return the number removed, or None if the cache could not be reached."""
        for attempt in range(attempts):
            try:
                return await self.inner.delete(*keys)
            except Exception as exc:  # noqa: BLE001
                self._failed("delete", exc)
                if attempt + 1 < attempts:
                    await asyncio.sleep(0.05 * (attempt + 1))
        return None

    async def delete(self, *keys: str) -> int:
        try:
            return await self.inner.delete(*keys)
        except Exception as exc:  # noqa: BLE001
            self._failed("delete", exc)
            return 0

    async def incr(self, key: str) -> int:
        try:
            return await self.inner.incr(key)
        except Exception as exc:  # noqa: BLE001
            self._failed("incr", exc)
            return 0

    async def health(self) -> Mapping[str, Any]:
        probe = getattr(self.inner, "health", None)
        try:
            base = dict(await probe()) if probe else {"ok": True}
        except Exception as exc:  # noqa: BLE001
            base = {"ok": False, "error": str(exc)}
        return {**base, "errors_since_start": self.errors, "fail_open": True}


class CachedEmbedder:
    def __init__(self, inner: Embedder, cache: Cache, ttl_seconds: int) -> None:
        self.inner = inner
        self.model_id = inner.model_id
        self.dimensions = inner.dimensions
        self._cache, self._ttl = cache, ttl_seconds
        self.hits = self.misses = 0

    def key(self, text: str, task: EmbedTask) -> str:
        digest = hashlib.sha256(text.encode()).hexdigest()
        return f"emb:{self.model_id}:{self.dimensions}:{task.value}:{digest}"

    async def embed(self, texts: Sequence[str], *, task: EmbedTask = EmbedTask.DOCUMENT) -> list[list[float]]:
        if not texts:
            return []
        raw = await self._cache.get_many([self.key(t, task) for t in texts])
        out: list[list[float] | None] = [from_float32_bytes(r) if r else None for r in raw]
        missing = [i for i, v in enumerate(out) if v is None]
        self.hits += len(texts) - len(missing)
        self.misses += len(missing)
        if missing:
            fresh = await self.inner.embed([texts[i] for i in missing], task=task)
            if len(fresh) != len(missing):
                raise LLMError(f"embedder returned {len(fresh)} vectors for {len(missing)} texts")
            for i, vec in zip(missing, fresh):
                out[i] = vec
                await self._cache.set(self.key(texts[i], task), to_float32_bytes(vec), ttl_seconds=self._ttl)
        return [v for v in out if v is not None]

    async def forget(self, texts: Sequence[str]) -> int | None:
        """Drop cached vectors for deleted content (both task types). Returns how many were
        removed, or None if the cache could not be reached (so callers can report it)."""
        keys = [self.key(t, task) for t in texts for task in EmbedTask]
        if not keys:
            return 0
        reliable = getattr(self._cache, "delete_reliably", None)
        return await reliable(*keys) if reliable else await self._cache.delete(*keys)

    async def health(self) -> Mapping[str, Any]:
        inner = getattr(self.inner, "health", None)
        base = dict(await inner()) if inner else {"ok": True}
        return {**base, "cache_hits": self.hits, "cache_misses": self.misses}


class ResilientEmbedder:
    """Timeout and retries apply per chunk of `batch_size` texts, and a retry repeats only the
    failed chunk. A chunk's timeout grows with its size (`everstate.vectors.embed_timeout`), so a
    single query keeps the tight budget and a large chunk is not cancelled while a local model is
    still working through it."""

    def __init__(self, inner: Embedder, *, timeout: float, retries: int, batch_size: int = 64) -> None:
        self.inner = inner
        self.model_id = inner.model_id
        self.dimensions = inner.dimensions
        self._timeout, self._retries, self._batch = timeout, retries, max(1, batch_size)

    def timeout_for(self, n_texts: int) -> float:
        return embed_timeout(self._timeout, n_texts)

    async def embed(self, texts: Sequence[str], *, task: EmbedTask = EmbedTask.DOCUMENT) -> list[list[float]]:
        out: list[list[float]] = []
        for start in range(0, len(texts), self._batch):
            chunk = list(texts[start:start + self._batch])
            out += await call_with_retries(lambda c=chunk: self.inner.embed(c, task=task),
                                           timeout=self.timeout_for(len(chunk)),
                                           retries=self._retries, what=f"embed[{self.model_id}]")
        return out

    async def health(self) -> Mapping[str, Any]:
        inner = getattr(self.inner, "health", None)
        return dict(await inner()) if inner else {"ok": True}


class ResilientLLM:
    def __init__(self, inner: LLM, *, timeout: float, retries: int) -> None:
        self.inner = inner
        self.model_id = inner.model_id
        self._timeout, self._retries = timeout, retries

    async def generate(self, request: LLMRequest) -> LLMResponse:
        try:
            return await call_with_retries(lambda: self.inner.generate(request), timeout=self._timeout,
                                           retries=self._retries, what=f"llm[{self.model_id}]")
        except LLMError:
            raise
        except Exception as exc:  # noqa: BLE001 - surface one typed error to callers
            raise LLMError(f"{self.model_id}: {exc}") from exc

    async def health(self) -> Mapping[str, Any]:
        inner = getattr(self.inner, "health", None)
        return dict(await inner()) if inner else {"ok": True, "model": self.model_id}


def unwrap(component: Any) -> Any:
    """The innermost adapter behind serving wrappers (for diagnostics and tests)."""
    while hasattr(component, "inner"):
        component = component.inner
    return component
