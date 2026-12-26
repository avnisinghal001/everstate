"""MCP server and ADK integration: both reach memory only through the authorized service."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from everstate import Everstate, MemoryService, MemoryStatus, ServiceConfig, Settings, principal_for
from everstate.api import create_app
from everstate.api.auth import AuthConfig
from everstate.integrations.adk import EverstateMemoryService, memory_tools
from everstate.mcp.server import EverstateClient, build_server

needs_mcp = pytest.mark.skipif(__import__("importlib").util.find_spec("mcp") is None, reason="needs the mcp extra")

pytestmark = pytest.mark.asyncio


def _engine() -> Everstate:
    s = Settings(profile="local")
    s.embedding.dimensions = 256
    return Everstate.from_settings(s)


def _svc(es: Everstate, email: str = "ada@acme.com") -> MemoryService:
    return MemoryService(es, principal_for(email, org_domains=["acme.com"]), ServiceConfig(frozenset({"acme.com"})))


async def _tool(server, name: str, **args):
    result = await server.call_tool(name, args)
    content = result[0] if isinstance(result, tuple) else result
    blocks = getattr(content, "content", content)
    if isinstance(result, tuple) and isinstance(result[1], dict):
        return result[1].get("result", result[1])
    return json.loads(blocks[0].text)


@needs_mcp
async def test_mcp_tools_go_through_the_api_with_an_api_key():
    es = _engine()
    app = create_app(engine=es, auth=AuthConfig(allowed_emails="acme.com", org_domains=frozenset({"acme.com"})))
    _, secret = await _svc(es).create_api_key("mcp")
    client = EverstateClient("http://everstate", secret, transport=httpx.ASGITransport(app=app))
    server = build_server(client)
    names = {t.name for t in await server.list_tools()}
    assert names == {"recall", "remember", "observe", "end_session", "list_proposals"}   # no promote tool

    saved = await _tool(server, "remember", key="editor", content="Ada uses Zed for code.")
    assert saved["status"] == "proposed" and saved["requires_review"] is True              # agents only propose
    assert (await _tool(server, "recall", query="Which editor does Ada use for code?"))["memories"] == []
    await _svc(es).promote([saved["id"]])
    hits = (await _tool(server, "recall", query="Which editor does Ada use for code?"))["memories"]
    assert hits and hits[0]["content"] == "Ada uses Zed for code."

    await _tool(server, "observe", session_id="cli-1", text="My favorite language is Python.")
    ended = await _tool(server, "end_session", session_id="cli-1")
    assert [p["key"] for p in ended["proposals"]] == ["favorite_language"]
    assert len((await _tool(server, "list_proposals"))["proposals"]) == 1

    with pytest.raises(ValueError):
        EverstateClient("http://everstate", "")
    bad = EverstateClient("http://everstate", "es_wrong", transport=httpx.ASGITransport(app=app))
    with pytest.raises(RuntimeError, match="401"):
        await bad.recall("anything")
    await client.aclose()


async def test_adk_tools_are_bound_to_the_principal_and_only_propose():
    es = _engine()
    ada, bob = _svc(es), _svc(es, "bob@acme.com")
    recall_memory, save_memory = memory_tools(ada)
    assert "user_id" not in recall_memory.__code__.co_varnames and "user_id" not in save_memory.__code__.co_varnames
    saved = await save_memory("favorite_language", "Ada's favorite language is Python.")
    assert saved["status"] == MemoryStatus.PROPOSED.value
    await ada.promote([saved["id"]])
    assert "Python" in (await recall_memory("What is Ada's favorite language?"))["context"]
    bob_recall, _ = memory_tools(bob)
    assert (await bob_recall("What is Ada's favorite language?"))["memories"] == []


async def test_adk_memory_service_records_and_consolidates_sessions():
    pytest.importorskip("google.adk")
    from google.genai import types

    es = _engine()
    memory = EverstateMemoryService(_svc(es))
    event = SimpleNamespace(author="user", content=types.Content(role="user", parts=[
        types.Part.from_text(text="My favorite language is Go.")]))
    await memory.add_session_to_memory(SimpleNamespace(id="adk-1", user_id="ada@acme.com", events=[event]))
    (proposal, _), = await _svc(es).proposals()
    assert proposal.key == "favorite_language" and proposal.status is MemoryStatus.PROPOSED
    await _svc(es).promote([proposal.id])
    found = await memory.search_memory(app_name="x", user_id="ada@acme.com", query="favorite language Go")
    assert found.memories and "Go" in found.memories[0].content.parts[0].text
    with pytest.raises(PermissionError):
        await memory.search_memory(app_name="x", user_id="bob@acme.com", query="anything")


async def test_adk_agent_builds_with_memory_tools():
    pytest.importorskip("google.adk")
    from everstate.integrations.adk import build_agent

    agent = build_agent(_svc(_engine()), model="gemini-2.5-flash")
    assert {getattr(t, "__name__", getattr(t, "name", "")) for t in agent.tools} == {"recall_memory", "save_memory"}
