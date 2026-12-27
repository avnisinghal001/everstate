"""Release-readiness regressions: concurrent and repeated imports, strict import validation, and
recall-cache entries that must not outlive a change of the relevance floor. Each case runs on the
in-process and Redis backends; the cross-instance cases need a shared backend (Redis)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest

from everstate import Everstate, MemoryService, Scope, ServiceConfig, principal_for
from everstate.domain import Conflict

from .conftest import ACTOR, TENANT

USER = Scope.parse("user:ada")
ORG_FILE = [{"scope": "org", "key": "tone", "content": "Use a formal tone.", "kind": "preference"}]
TRANSCRIPT = "user: My name is Ada.\nassistant: Hi Ada.\nuser: I prefer tea.\nassistant: Noted."


def _svc(es, email="ada@acme.com"):
    return MemoryService(es, principal_for(email, org_domains=["acme.com"]), ServiceConfig(org_domains=frozenset({"acme.com"})))


def _interleave(component, method: str):
    """Delay every call's result, so concurrent requests all act on what they read before any of
    them writes, as with a slow backend (in-process adapters otherwise never suspend)."""
    real = getattr(component, method)

    async def slow(*args, **kwargs):
        result = await real(*args, **kwargs)
        await asyncio.sleep(0.01)
        return result

    return patch.object(component, method, side_effect=slow)


@asynccontextmanager
async def _replica(es):
    """A second engine on the same backend: another service instance."""
    if es.rt.settings.store != "redis":
        pytest.skip("in-process engines do not share state")
    other = Everstate.from_settings(es.rt.settings.model_copy(deep=True))
    try:
        yield other
    finally:
        await other.aclose()


# ---------------------------------------------------------------- concurrent proposal imports
@pytest.mark.asyncio
async def test_concurrent_imports_do_not_duplicate_proposals(es):
    ada = _svc(es)
    with _interleave(es.rt.store, "find"):
        results = await asyncio.gather(*(ada.import_memories(ORG_FILE) for _ in range(4)))
    assert sum(r["proposed"] for r in results) == 1
    assert sum(r["unchanged"] for r in results) == 3
    assert len(await ada.proposals()) == 1


@pytest.mark.asyncio
async def test_imports_on_two_instances_do_not_duplicate_proposals(es):
    async with _replica(es) as other:
        results = await asyncio.gather(_svc(es).import_memories(ORG_FILE), _svc(other).import_memories(ORG_FILE),
                                       _svc(es).import_memories(ORG_FILE), _svc(other).import_memories(ORG_FILE))
        assert sum(r["proposed"] for r in results) == 1
        assert len(await _svc(es).proposals()) == 1


@pytest.mark.asyncio
async def test_a_reviewed_proposal_is_not_requeued_by_a_reimport(es):
    ada, boss = _svc(es), MemoryService(es, principal_for("boss@acme.com", org_domains=["acme.com"], admins=["boss@acme.com"]),
                                        ServiceConfig(org_domains=frozenset({"acme.com"})))
    await ada.import_memories(ORG_FILE)
    (proposal,) = await ada.proposals()
    await boss.reject([proposal[0].id], "not our style")
    again = await ada.import_memories(ORG_FILE)
    assert (again["proposed"], again["unchanged"]) == (0, 1)
    assert not await ada.proposals()


# ---------------------------------------------------------------- concurrent transcript imports
@pytest.mark.asyncio
async def test_concurrent_transcript_imports_do_not_duplicate_turns(es):
    ada = _svc(es)
    with _interleave(es.rt.events, "read"):
        results = await asyncio.gather(*(ada.import_transcript(session="imp", content=TRANSCRIPT) for _ in range(3)),
                                       return_exceptions=True)
    assert all(r == (4, "text") or isinstance(r, Conflict) for r in results), results
    assert sum(r == (4, "text") for r in results) >= 1
    assert await ada.import_transcript(session="imp", content=TRANSCRIPT) == (4, "text")   # retry after a 409
    assert [e.payload["text"] for e in await ada.session_events("imp")] == \
        ["My name is Ada.", "Hi Ada.", "I prefer tea.", "Noted."]


@pytest.mark.asyncio
async def test_transcript_imports_on_two_instances_do_not_duplicate_turns(es):
    async with _replica(es) as other:
        results = await asyncio.gather(_svc(es).import_transcript(session="imp", content=TRANSCRIPT),
                                       _svc(other).import_transcript(session="imp", content=TRANSCRIPT),
                                       return_exceptions=True)
        assert all(r == (4, "text") or isinstance(r, Conflict) for r in results), results
        await _svc(other).import_transcript(session="imp", content=TRANSCRIPT)
        assert len(await _svc(es).session_events("imp")) == 4


@pytest.mark.asyncio
async def test_a_deleted_session_can_be_imported_again(es):
    ada = _svc(es)
    await ada.import_transcript(session="imp", content=TRANSCRIPT)
    await ada.forget_session("imp")
    assert await ada.import_transcript(session="imp", content=TRANSCRIPT) == (4, "text")
    assert len(await ada.session_events("imp")) == 4


# ---------------------------------------------------------------- several values for one key
@pytest.mark.asyncio
async def test_retrying_a_file_with_several_values_for_one_key_adds_no_versions(es):
    ada = _svc(es)
    file = [{"key": "editor", "content": "I use Zed.", "kind": "preference"},
            {"key": "pet", "content": "I have a cat."},
            {"key": "editor", "content": "I use Vim.", "kind": "preference"}]
    first = await ada.import_memories(file)
    (row,) = [m for m in await ada.memories() if m.key == "editor"]
    assert row.content == "I use Vim."                         # the file's last value wins
    versions = len(await ada.history(row.id))
    assert (first["active"], first["replaced_in_file"]) == (2, 1)
    for _ in range(2):
        again = await ada.import_memories(file)
        assert (again["active"], again["unchanged"], again["replaced_in_file"]) == (0, 2, 1)
    assert len(await ada.history(row.id)) == versions == 1


@pytest.mark.asyncio
async def test_an_invalid_later_entry_does_not_discard_an_earlier_valid_one(es):
    ada = _svc(es)
    file = [{"key": "editor", "content": "I use Zed.", "kind": "preference"},
            {"key": "editor", "content": {"text": "I use Vim."}},
            {"key": " editor ", "content": "I use Vim.", "kind": "nonsense"},
            {"key": "editor", "content": "I use Vim.", "confidence": True}]
    result = await ada.import_memories(file)
    assert (result["active"], result["replaced_in_file"]) == (1, 0)
    assert [e["index"] for e in result["errors"]] == [1, 2, 3]
    assert [m.content for m in await ada.memories() if m.key == "editor"] == ["I use Zed."]


def _dashboard_batches(items: list, size: int) -> list[dict]:
    """The dashboard's own batching (web/src/lib/importBatches.ts), run in Node."""
    import json
    import shutil
    import subprocess
    from pathlib import Path

    module = Path(__file__).resolve().parents[2] / "web" / "src" / "lib" / "importBatches.ts"
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    script = (f"import {{ importBatches }} from {json.dumps(module.as_uri())};"
              "let s = ''; process.stdin.on('data', (c) => s += c).on('end', () =>"
              f" process.stdout.write(JSON.stringify(importBatches(JSON.parse(s), {size}))));")
    run = subprocess.run(["node", "--input-type=module", "-e", script], input=json.dumps(items),
                         capture_output=True, text=True, timeout=60, check=False)
    if run.returncode and ("Unknown file extension" in run.stderr or "strip-types" in run.stderr):
        pytest.skip("this Node cannot load TypeScript (needs 22.18+)")
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


@pytest.mark.asyncio
async def test_dashboard_batches_give_the_same_result_as_one_request(es):
    """The dashboard sends a file in 25-item requests. Repeated keys, invalid later entries and
    team ids spelt differently must end up exactly as if the file were sent in one request,
    on the first import and on a retry."""
    file = [{"key": "editor", "content": "I use Zed.", "kind": "preference"},
            {"scope": "team", "scope_id": "Eng", "key": "tone", "content": "Write briefly."},
            *({"key": f"fact{i}", "content": f"Fact number {i}."} for i in range(30)),
            {"key": "editor ", "content": "I use Vim.", "kind": "preference"},
            {"key": "editor", "content": ["not", "text"]},
            *({"key": f"fact{i}", "content": f"Fact number {i}, revised."} for i in range(25, 35)),
            {"scope": "team", "scope_id": " eng", "key": "tone", "content": "Write very briefly."},
            {"key": "tone", "content": "x", "kind": "nonsense", "scope": "team", "scope_id": "eng"},
            "not an object"]
    batches = _dashboard_batches(file, 25)
    assert len(batches) > 1 and sorted(i for b in batches for i in b["indexes"]) == list(range(len(file)))

    async def run(svc, batched):
        await svc.create_team("eng")
        totals = []
        for _ in range(2):                                     # first import, then a retry
            parts = [await svc.import_memories(b["items"]) for b in batches] if batched else [await svc.import_memories(file)]
            totals.append({k: sum(p[k] for p in parts) for k in ("active", "proposed", "unchanged", "replaced_in_file")}
                          | {"errors": sum(len(p["errors"]) for p in parts)})
        rows = await svc.memories(statuses=None)
        versions = sorted((m.scope.level.value, m.key, m.content, m.status.value) for m in rows)
        return totals, versions

    single = await run(_svc(es, "ada@acme.com"), batched=False)
    beta = MemoryService(es, principal_for("ada@beta.com", org_domains=["beta.com"]),
                         ServiceConfig(org_domains=frozenset({"beta.com"})))
    batched = await run(beta, batched=True)
    assert batched == single
    (first, retry), versions = single
    assert first == {"active": 36, "proposed": 1, "unchanged": 0, "replaced_in_file": 7, "errors": 3}
    assert (retry["active"], retry["proposed"], retry["unchanged"]) == (0, 0, 37)
    assert [v for v in versions if v[1] in {"editor", "tone", "fact25"}] == [
        ("team", "tone", "Write very briefly.", "proposed"), ("user", "editor", "I use Vim.", "active"),
        ("user", "fact25", "Fact number 25, revised.", "active")]
    assert len(versions) == 37                                  # one per slot: no intermediate versions


# ---------------------------------------------------------------- strict validation
@pytest.mark.asyncio
@pytest.mark.parametrize("item", [
    {"key": {"a": 1}, "content": "object key"},
    {"key": ["a"], "content": "array key"},
    {"key": True, "content": "boolean key"},
    {"key": 7, "content": "number key"},
    {"key": "k", "content": {"text": "object content"}},
    {"key": "k", "content": ["array", "content"]},
    {"key": "k", "content": True},
    {"key": "k", "content": 42},
    {"key": "k", "content": "ok", "kind": ["fact"]},
    {"key": "k", "content": "ok", "scope": {"level": "user"}},
    {"key": "k", "content": "ok", "scope": "team", "scope_id": 5},
    {"key": "k", "content": "ok", "confidence": True},
    {"key": "k", "content": "ok", "confidence": "0.5"},
    {"key": "k", "content": "ok", "confidence": float("nan")},
])
async def test_import_rejects_non_string_keys_and_content(es, item):
    result = await _svc(es).import_memories([item])
    assert result["active"] == result["proposed"] == 0 and len(result["errors"]) == 1, result
    assert not await _svc(es).memories()


# ---------------------------------------------------------------- the floor and the recall cache
@pytest.mark.asyncio
async def test_a_raised_floor_is_not_bypassed_by_a_cached_recall(es):
    await es.remember(TENANT, ACTOR, scope=USER, key="pet", content="Ada has a grey cat named Pixel.")
    es.rt.settings.recall.min_similarity = 0.0
    assert (await es.recall(TENANT, "grey cat Pixel", scopes=[USER])).memories
    es.rt.settings.recall.min_similarity = 0.99
    raised = await es.recall(TENANT, "grey cat Pixel", scopes=[USER])
    assert not raised.memories and not raised.cache_hit


@pytest.mark.asyncio
async def test_instances_with_different_floors_do_not_share_cached_recalls(es):
    await es.remember(TENANT, ACTOR, scope=USER, key="pet", content="Ada has a grey cat named Pixel.")
    es.rt.settings.recall.min_similarity = 0.0
    assert (await es.recall(TENANT, "grey cat Pixel", scopes=[USER])).memories
    async with _replica(es) as other:
        other.rt.settings.recall.min_similarity = 0.99
        assert not (await other.recall(TENANT, "grey cat Pixel", scopes=[USER])).memories
