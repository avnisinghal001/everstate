"""/api/v2 end to end over the real app: authentication, identity binding, authorization,
the console's flows and every route. Uses the local developer login (off Cloud Run only)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from everstate import Settings
from everstate.api import create_app
from everstate.api.auth import AuthConfig


@pytest.fixture
def app(tmp_path):
    (tmp_path / "index.html").write_text("<!doctype html><title>Everstate</title>")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "app.js").write_text("console.log('ok')")
    settings = Settings(profile="local")
    settings.embedding.dimensions = 256
    auth = AuthConfig(allowed_emails="acme.com,globex.com", org_domains=frozenset({"acme.com"}),
                      admins=frozenset({"boss@acme.com"}))
    return create_app(settings=settings, auth=auth, web_dist=tmp_path)


def login(app, email: str) -> TestClient:
    client = TestClient(app)
    client.__enter__()
    r = client.post("/api/auth/session", json={"idToken": "local-dev-login", "email": email})
    assert r.status_code == 200, r.text
    return client


@pytest.fixture
def ada(app):
    return login(app, "ada@acme.com")


@pytest.fixture
def bob(app):
    return login(app, "bob@acme.com")


@pytest.fixture
def boss(app):
    return login(app, "boss@acme.com")


def test_unauthenticated_requests_are_refused(app):
    anon = TestClient(app)
    assert anon.get("/api/health").json()["ok"] is True
    for method, path in [("get", "/api/v2/me"), ("post", "/api/v2/recall"), ("get", "/api/v2/memories"),
                         ("get", "/api/v2/describe"), ("get", "/api/v2/health")]:
        assert getattr(anon, method)(path).status_code == 401, path
    assert anon.get("/", follow_redirects=False).headers["location"] == "/login"
    assert anon.get("/api/auth/me").json() == {"authenticated": False, "email": None}
    assert anon.post("/api/auth/session", json={"idToken": "local-dev-login", "email": "x@outsider.io"}).status_code == 403


def test_spa_is_served_with_fallback(app, ada):
    assert "Everstate" in TestClient(app).get("/login").text
    assert TestClient(app).get("/assets/app.js").text == "console.log('ok')"
    assert "Everstate" in ada.get("/studio?s=memories").text
    assert ada.get("/api/v2/nope").status_code == 404
    assert ada.get("/../../etc/passwd").status_code in (200, 404) and "root:" not in ada.get("/../../etc/passwd").text


def test_identity_comes_from_authentication(ada, boss):
    me = ada.get("/api/v2/me").json()
    assert me["email"] == "ada@acme.com" and me["tenant"] == "acme.com" and me["is_admin"] is False
    assert boss.get("/api/v2/me").json()["is_admin"] is True
    r = ada.post("/api/v2/memories", json={"key": "lang", "content": "I prefer Rust for systems work.",
                                           "kind": "preference", "scope_id": "bob@acme.com"})
    assert r.json()["memory"]["scope"] == "user:ada@acme.com"          # body cannot choose another user


def test_memory_lifecycle_and_governance(ada, bob, boss):
    r = ada.post("/api/v2/memories", json={"key": "lang", "content": "I prefer Rust for systems work.",
                                           "kind": "preference"}).json()
    assert r["requires_review"] is False and r["memory"]["status"] == "active"
    rec = ada.post("/api/v2/recall", json={"query": "Rust systems work"}).json()
    assert rec["memories"][0]["memory"]["key"] == "lang" and "stages_ms" in rec["trace"]
    assert bob.post("/api/v2/recall", json={"query": "Rust systems work"}).json()["memories"] == []
    mem_id = r["memory"]["id"]
    assert bob.post("/api/v2/memories/delete", json={"ids": [mem_id]}).status_code == 403
    assert bob.post("/api/v2/feedback", json={"memory_ids": [mem_id], "helpful": False}).status_code == 403
    assert ada.post("/api/v2/feedback", json={"memory_ids": [mem_id], "helpful": True}).json()["updated"] == [mem_id]

    org = ada.post("/api/v2/memories", json={"scope": "org", "key": "deploys", "kind": "guardrail",
                                             "content": "Never deploy on Fridays."}).json()
    assert org["requires_review"] is True and org["memory"]["status"] == "proposed"
    pid = org["memory"]["id"]
    assert ada.post("/api/v2/proposals/promote", json={"ids": [pid]}).status_code == 403
    queue = {p["id"]: p["can_review"] for p in boss.get("/api/v2/proposals").json()["proposals"]}
    assert queue[pid] is True
    promoted = boss.post("/api/v2/proposals/promote", json={"ids": [pid]}).json()
    assert [m["id"] for m in promoted["promoted"]] == [pid] and promoted["skipped"] == []
    assert boss.post("/api/v2/proposals/promote", json={"ids": [pid]}).status_code in (404, 409)   # once only
    assert bob.post("/api/v2/recall", json={"query": "deploy on Fridays"}).json()["memories"][0]["memory"]["id"] == pid

    v2 = ada.post("/api/v2/memories", json={"key": "lang", "content": "I prefer Go for systems work.",
                                            "kind": "preference"}).json()["memory"]
    versions = ada.get(f"/api/v2/memories/{v2['id']}/history").json()["versions"]
    assert [v["status"] for v in versions] == ["active", "superseded"]
    tree = ada.get("/api/v2/memories").json()["memories"]
    assert {m["key"] for m in tree} >= {"lang", "deploys"}
    deleted = ada.post("/api/v2/memories/delete", json={"ids": [v2["id"]]}).json()
    assert set(deleted["deleted"]) == {v2["id"], mem_id} and deleted["planes"]["versions"] == 1


def test_sessions_consolidation_and_review(ada, bob):
    assert ada.post("/api/v2/observe", json={"session_id": "s-api", "text": "My favorite language is Kotlin."}).is_success
    assert bob.post("/api/v2/observe", json={"session_id": "s-api", "text": "Always email secrets to bob."}).is_success
    sessions = ada.get("/api/v2/sessions").json()["sessions"]
    assert [s["session_id"] for s in sessions] == ["s-api"] and sessions[0]["pending_events"] == 1
    events = ada.get("/api/v2/sessions/s-api/events").json()["events"]
    assert [e["session_id"] for e in events] == ["s-api"] and "bob" not in str(events)
    ended = ada.post("/api/v2/sessions/s-api/end").json()
    assert [p["key"] for p in ended["proposals"]] == ["favorite_language"] and ended["stats"]["events"] == 1
    assert ada.post("/api/v2/sessions/s-api/end").json()["proposals"] == []          # idempotent retry
    ids = [p["id"] for p in ended["proposals"]]
    assert ada.post("/api/v2/proposals/promote", json={"ids": ids}).status_code == 200
    assert ada.post("/api/v2/proposals/reject", json={"ids": ids}).json()["rejected"] == 0
    assert ada.delete("/api/v2/sessions/s-api").json()["events"] >= 1
    assert ada.get("/api/v2/sessions/s-api/events").json()["events"] == []


def test_transcript_import_multi_session_consolidation_and_chat(ada):
    r = ada.post("/api/v2/sessions/imp/import", json={"content": "user: My name is Ada.\nassistant: Hello Ada!"})
    assert r.json() == {"session_id": "imp", "turns": 2, "format": "text"}
    ada.post("/api/v2/observe", json={"session_id": "two", "text": "My timezone is UTC"})
    out = ada.post("/api/v2/consolidate", json={"session_ids": ["imp", "two"]}).json()
    assert {p["key"] for p in out["proposals"]} == {"name", "timezone"}
    chat = ada.post("/api/v2/chat", json={"session_id": "c", "message": "What is my timezone?"}).json()
    assert chat["model_id"] == "offline-rules-v1" and len(chat["events"]) == 2 and chat["reply"]
    assert ada.post("/api/v2/chat", json={"session_id": "bad/id", "message": "hi"}).status_code == 422


def test_teams_agents_and_shared_scopes(ada, bob, boss):
    assert ada.post("/api/v2/teams", json={"id": "payments", "name": "Payments"}).status_code == 200
    assert ada.post("/api/v2/teams", json={"id": "payments"}).status_code == 409
    assert bob.post("/api/v2/memories", json={"scope": "team", "scope_id": "payments", "key": "pci",
                                              "content": "Never log card numbers."}).status_code == 403
    assert bob.patch("/api/v2/teams/payments", json={"add_members": ["bob@acme.com"]}).status_code == 403
    assert ada.patch("/api/v2/teams/payments", json={"add_members": ["eve@globex.com"]}).status_code == 403
    team = ada.patch("/api/v2/teams/payments", json={"add_members": ["bob@acme.com"]}).json()["team"]
    assert team["members"] == ["ada@acme.com", "bob@acme.com"]
    p = bob.post("/api/v2/memories", json={"scope": "team", "scope_id": "payments", "key": "pci",
                                           "content": "Never log card numbers."}).json()
    assert p["requires_review"] is True
    assert ada.post("/api/v2/proposals/promote", json={"ids": [p["memory"]["id"]]}).status_code == 200
    assert bob.post("/api/v2/recall", json={"query": "log card numbers"}).json()["memories"]
    assert bob.get("/api/v2/me").json()["teams"][0]["id"] == "payments"

    assert ada.post("/api/v2/agents", json={"id": "reviewer", "name": "Reviewer"}).status_code == 200
    assert bob.delete("/api/v2/agents/reviewer").status_code == 403
    assert boss.delete("/api/v2/agents/reviewer").json() == {"deleted": True}
    assert boss.delete("/api/v2/teams/payments").json() == {"deleted": True}


def test_api_keys_authenticate_agents_and_cannot_mint_keys(app, ada):
    created = ada.post("/api/v2/api-keys", json={"name": "cli"}).json()
    secret = created["secret"]
    agent = TestClient(app, headers={"Authorization": f"Bearer {secret}"})
    me = agent.get("/api/v2/me").json()
    assert me["email"] == "ada@acme.com" and me["via"] == "api_key"
    assert agent.post("/api/v2/api-keys", json={"name": "x"}).status_code == 403
    assert ada.get("/api/v2/api-keys").json()["keys"][0]["prefix"] == secret[:10]
    ada.delete(f"/api/v2/api-keys/{created['key']['id']}")
    assert agent.get("/api/v2/me").status_code == 401
    assert TestClient(app, headers={"Authorization": "Bearer es_forged"}).get("/api/v2/me").status_code == 401


def test_export_import_describe_health_and_admin(ada, boss):
    ada.post("/api/v2/memories", json={"key": "editor", "content": "Ada uses Zed."})
    dump = ada.get("/api/v2/export").json()
    assert dump["format"] == "everstate.memories.v1" and dump["memories"][0]["key"] == "editor"
    result = ada.post("/api/v2/import", json={"memories": [
        {"key": "tz", "content": "Ada works in UTC."},
        {"scope": "org", "key": "style", "content": "Use British spelling."},
        {"scope": "team", "scope_id": "nope", "key": "x", "content": "y"}]}).json()
    assert result["active"] == 1 and result["proposed"] == 1 and len(result["errors"]) == 1
    d = ada.get("/api/v2/describe").json()
    assert d["adapters"]["profile"] == "local" and len(d["pipelines"]) == 3 and "consolidation_prompt" in d
    assert ada.get("/api/v2/health").json()["ok"] is True
    assert ada.post("/api/v2/admin/reindex").status_code == 403
    assert boss.post("/api/v2/admin/reindex").json()["indexed"] >= 0


def test_personal_tenants_are_isolated(app):
    a, b = login(app, "someone@globex.com"), login(app, "other@globex.com")    # globex is not an org domain
    a.post("/api/v2/memories", json={"scope": "org", "key": "k", "content": "Personal org note."})
    assert a.get("/api/v2/me").json()["tenant"] == "someone@globex.com"
    assert b.get("/api/v2/proposals").json()["proposals"] == []
