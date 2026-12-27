"""Composition root: Settings -> Runtime.

The only place that decides *which* adapters run. Everything else depends on ports.

Wrapping applied here (see everstate.serving):
    cache     SafeCache (fail-open) around any configured cache
    embedder  ResilientEmbedder (timeout + retries), then CachedEmbedder unless cache=none
    llm       ResilientLLM (timeout + retries, one typed LLMError)
"""

from __future__ import annotations

from everstate.config import Settings
from everstate.registry import BuildContext, Registry, registry as default_registry
from everstate.runtime import Runtime
from everstate.serving import CachedEmbedder, ResilientEmbedder, ResilientLLM, SafeCache


def build_runtime(settings: Settings | None = None, *, registry: Registry | None = None) -> Runtime:
    settings = settings or Settings.from_env()
    reg = registry or default_registry
    ctx = BuildContext()

    def make(port: str, name: str):  # noqa: ANN202
        return reg.build(port, name, settings, ctx)

    cache = SafeCache(make("cache", settings.cache))
    embedder = ResilientEmbedder(make("embedder", settings.embedder), timeout=settings.embedding.timeout_seconds,
                                 retries=settings.llm_settings.retries, batch_size=settings.embedding.batch_size)
    if settings.cache != "none":
        embedder = CachedEmbedder(embedder, cache, settings.recall.embedding_cache_ttl_seconds)
    llm = ResilientLLM(make("llm", settings.llm),
                       timeout=settings.llm_settings.timeout_seconds, retries=settings.llm_settings.retries)

    return Runtime(
        settings=settings,
        embedder=embedder,
        llm=llm,
        store=make("store", settings.store),
        index=make("index", settings.index),
        cache=cache,
        events=make("events", settings.events),
        directory=make("directory", settings.directory),
        researcher=make("researcher", settings.researcher),
        ctx=ctx,
    )
