"""Semantic retrieval with a real embedding model (EmbeddingGemma via Ollama).

Skipped unless Ollama is running with `embeddinggemma` pulled. Proves the system
retrieves by meaning: queries share almost no words with the memories they hit.
"""

from __future__ import annotations

import httpx
import pytest

from everstate import Everstate, MemoryKind, Scope

from .conftest import ACTOR, REDIS_UP, TENANT, make_settings


def _ollama_ready() -> bool:
    try:
        tags = httpx.get("http://localhost:11434/api/tags", timeout=1).json()
        return any(m["name"].startswith("embeddinggemma") for m in tags.get("models", []))
    except Exception:
        return False


pytestmark = [pytest.mark.ollama, pytest.mark.skipif(not _ollama_ready(), reason="Ollama + embeddinggemma not available")]

USER = Scope.parse("user:ada")
FACTS = {
    "diet": "Ada is vegetarian and doesn't eat meat or fish.",
    "commute": "Ada cycles to the office every morning.",
    "language": "Ada writes most of her backend services in Go.",
    "pet": "Ada has a grey cat named Pixel.",
    "timezone": "Ada works from Lisbon, on Western European Time.",
}
PARAPHRASES = {
    "diet": "Should I book a steakhouse for the team dinner with her?",
    "commute": "How does she get to work?",
    "language": "Which programming language should the new microservice use for her team?",
    "pet": "Does she own any animals?",
    "timezone": "What hours is she awake for a call?",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["local", pytest.param("redis", marks=pytest.mark.redis)])
async def test_paraphrase_retrieval_top1(profile):
    if profile == "redis" and not REDIS_UP:
        pytest.skip("Redis not available")
    settings = make_settings(profile, embedder="ollama")
    settings.embedding.dimensions = 768
    settings.recall.min_similarity = 0.0    # ranking only; the relevance floor is tested below
    async with Everstate.from_settings(settings) as es:
        for key, text in FACTS.items():
            await es.remember(TENANT, ACTOR, scope=USER, key=key, content=text, kind=MemoryKind.FACT)
        correct = 0
        for key, question in PARAPHRASES.items():
            r = await es.recall(TENANT, question, scopes=[USER], k=1, use_cache=False)
            correct += bool(r.memories) and r.memories[0].memory.key == key
        assert correct >= 4, f"semantic top-1 {correct}/5"


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["local", pytest.param("redis", marks=pytest.mark.redis)])
async def test_relevance_floor_answers_questions_and_leaves_unrelated_ones_empty(profile):
    """The manual-test case: with 8 profile memories, every answerable question finds its memory
    and an unrelated one (blood group) returns nothing, with the calibrated EmbeddingGemma floor."""
    from benchmarks.datasets import PROFILE, PROFILE_NEGATIVES

    if profile == "redis" and not REDIS_UP:
        pytest.skip("Redis not available")
    settings = make_settings(profile, embedder="ollama")
    settings.embedding.dimensions = 768
    async with Everstate.from_settings(settings) as es:
        assert es.describe()["recall_weights"]["min_similarity_source"] == "calibrated"
        for key, text, _ in PROFILE:
            await es.remember(TENANT, ACTOR, scope=USER, key=key, content=text, kind=MemoryKind.FACT)
        for key, _, question in PROFILE:
            r = await es.recall(TENANT, question, scopes=[USER], use_cache=False)
            assert r.memories and r.memories[0].memory.key == key, question
        assert not (await es.recall(TENANT, "What is my blood group?", scopes=[USER], use_cache=False)).memories
        empty = [not (await es.recall(TENANT, q, scopes=[USER], use_cache=False)).memories for q in PROFILE_NEGATIVES]
        assert sum(empty) >= 12, f"only {sum(empty)}/{len(empty)} unrelated questions returned nothing"
