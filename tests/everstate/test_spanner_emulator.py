"""Spanner adapters against the Cloud Spanner emulator (no credentials, no cost).

    docker run -d -p 9010:9010 gcr.io/cloud-spanner-emulator/emulator
    SPANNER_EMULATOR_HOST=localhost:9010 pytest tests/everstate/test_spanner_emulator.py

Skipped unless SPANNER_EMULATOR_HOST is set. The emulator is not a performance or
contention model of production Spanner (it serializes transactions); it verifies schema,
SQL and transactional semantics.
"""

from __future__ import annotations

import os
import uuid

import pytest
import pytest_asyncio

from everstate import Everstate, MemoryService, Scope, ServiceConfig, Settings, principal_for
from everstate.registry import BuildContext, registry
from everstate.testing import check_directory, check_events, check_store, check_store_concurrency

pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not os.environ.get("SPANNER_EMULATOR_HOST"),
                                                      reason="set SPANNER_EMULATOR_HOST to run against the emulator")]
PROJECT, INSTANCE, DIMS = "emulator-test", "everstate-test", 8


@pytest.fixture(scope="module")
def database_id() -> str:
    from google.cloud import spanner

    from everstate.adapters.google.spanner import ddl

    client = spanner.Client(project=PROJECT)
    instance = client.instance(INSTANCE, configuration_name=f"projects/{PROJECT}/instanceConfigs/emulator-config",
                               node_count=1)
    if not instance.exists():
        instance.create().result(60)
    name = f"es_{uuid.uuid4().hex[:12]}"
    instance.database(name, ddl_statements=ddl(dimensions=DIMS)).create().result(120)
    return name


def _settings(database_id: str) -> Settings:
    s = Settings(profile="gcp", cache="memory", embedder="hashing", llm="offline", allow_ephemeral=True)
    s.google.project, s.google.spanner_instance, s.google.spanner_database = PROJECT, INSTANCE, database_id
    s.embedding.dimensions = DIMS
    return s


async def _check(database_id: str, port: str, check, **kwargs) -> None:
    ctx = BuildContext()
    try:
        await check(registry.build(port, "spanner", _settings(database_id), ctx), **kwargs)
    finally:
        await ctx.aclose()


async def test_spanner_store_contract(database_id):
    await _check(database_id, "store", check_store, dimensions=DIMS)


async def test_spanner_store_concurrency_contract(database_id):
    await _check(database_id, "store", check_store_concurrency, dimensions=DIMS)


async def test_spanner_events_contract(database_id):
    await _check(database_id, "events", check_events)


async def test_spanner_directory_contract(database_id):
    await _check(database_id, "directory", check_directory)


@pytest_asyncio.fixture
async def es(database_id):
    engine = Everstate.from_settings(_settings(database_id))
    async with engine:
        yield engine


async def test_spanner_exact_knn_recall_and_cascade_delete(es):
    svc = MemoryService(es, principal_for(f"ada-{uuid.uuid4().hex[:6]}@acme.com", org_domains=["acme.com"]),
                        ServiceConfig(org_domains=frozenset({"acme.com"})))
    user = svc.principal.user_scope
    v1, _ = await svc.remember(scope=user, key="editor", content="Ada uses Vim for code.")
    v2, _ = await svc.remember(scope=user, key="editor", content="Ada uses Zed for code.")
    result = await svc.recall("Which editor does Ada use for code?")
    assert [m.memory.id for m in result.memories] == [v2.id]          # superseded row filtered in SQL
    assert result.trace["candidates"] >= 1

    await svc.observe("My favorite language is Python.", session="s1")
    (proposal,) = (await svc.consolidate(["s1"])).proposals
    await svc.promote([proposal.id])
    receipt = await svc.forget([v2.id, proposal.id])
    assert {v1.id, v2.id, proposal.id} <= set(receipt.memory_ids) and receipt.planes["events"] == 1
    assert not (await svc.recall("Which editor does Ada use for code?")).memories
    assert Scope.parse(user.key) == user
