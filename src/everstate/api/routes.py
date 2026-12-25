"""/api/v2: every memory operation over HTTP, each one through MemoryService.

Identity binding: the caller's email, tenant and admin role come from authentication
(request.state.principal). Request bodies never say who the caller is; scope ids for user and
org scopes are derived from identity, session ids are namespaced per user on the server.
"""

from __future__ import annotations

import time
from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from everstate.domain import Event, Forbidden, Memory, MemoryKind, MemoryStatus, RecallResult
from everstate.engine import Everstate
from everstate.service import MemoryService, ServiceConfig

router = APIRouter(prefix="/api/v2", tags=["everstate"])

ScopeName = Literal["org", "team", "agent", "user", "session"]


def service(request: Request) -> MemoryService:
    app = request.app.state
    return MemoryService(app.engine, request.state.principal, ServiceConfig(org_domains=app.auth.org_domains))


# ---------------------------------------------------------------- serialization
def memory_json(m: Memory, **extra: Any) -> dict[str, Any]:
    data = m.to_dict()
    data.pop("tenant_id", None)
    if m.scope.level.value == "session" and "/" in m.scope.id:   # show the caller's own session id
        data["scope_id"] = m.scope.id.split("/", 1)[1]
    return {**data, **extra}


def event_json(e: Event, email: str) -> dict[str, Any]:
    data = e.to_dict()
    prefix = f"{email}/"
    if data.get("session_id", "") and data["session_id"].startswith(prefix):
        data["session_id"] = data["session_id"][len(prefix):]
    data.pop("tenant_id", None)
    return data


def recall_json(r: RecallResult) -> dict[str, Any]:
    return {
        "memories": [{"memory": memory_json(sm.memory), "score": sm.score, "components": dict(sm.components)}
                     for sm in r.memories],
        "suppressed": [{"memory_id": s.memory.id, "key": s.memory.key, "winner_id": s.winner_id, "reason": s.reason}
                       for s in r.suppressed],
        "context": r.context_block(),
        "latency_ms": r.latency_ms,
        "cache_hit": r.cache_hit,
        "trace": dict(r.trace),
    }


# ---------------------------------------------------------------- schemas
class RememberBody(BaseModel):
    scope: ScopeName = "user"
    scope_id: str | None = Field(None, description="team / agent / session id; ignored for user and org")
    key: str = Field(..., min_length=1, max_length=200)
    content: str = Field(..., min_length=1, max_length=4000)
    kind: MemoryKind = MemoryKind.FACT
    confidence: float = Field(1.0, ge=0, le=1)
    session_id: str | None = None
    review: bool = Field(False, description="store as a proposal that needs approval, even in your own scope")


class RecallBody(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    k: int = Field(8, ge=1, le=50)
    teams: list[str] | None = Field(None, description="team ids to include; omit for every team you belong to")
    agents: list[str] | None = Field(None, description="agent ids to include; omit for every agent you own")
    session_id: str | None = None
    kinds: list[MemoryKind] | None = None
    include_org: bool = True


class ObserveBody(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=128)
    text: str = Field(..., min_length=1, max_length=20_000)
    role: Literal["user", "assistant", "tool"] = "user"


class IdsBody(BaseModel):
    ids: list[str] = Field(..., min_length=1, max_length=500)
    reason: str = Field("", max_length=500)


class FeedbackBody(BaseModel):
    memory_ids: list[str] = Field(..., min_length=1, max_length=50)
    helpful: bool


class ConsolidateBody(BaseModel):
    session_ids: list[str] = Field(..., min_length=1, max_length=50)
    scope: ScopeName = "user"
    scope_id: str | None = None
    min_confidence: float = Field(0.6, ge=0, le=1)


class EndSessionBody(BaseModel):
    scope: ScopeName = "user"
    scope_id: str | None = None
    min_confidence: float = Field(0.6, ge=0, le=1)


class ImportTranscriptBody(BaseModel):
    content: str = Field(..., min_length=1, max_length=2_000_000)
    format: Literal["auto", "json", "jsonl", "text"] = "auto"


class ChatBody(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=128)
    message: str = Field(..., min_length=1, max_length=8000)
    mode: Literal["assistant", "interview"] = "assistant"


class ResearchBody(BaseModel):
    question: str = Field(..., min_length=3, max_length=1000)


class MemoryImport(BaseModel):
    scope: ScopeName = "user"
    scope_id: str | None = None
    key: str = Field(..., min_length=1, max_length=200)
    content: str = Field(..., min_length=1, max_length=4000)
    kind: MemoryKind = MemoryKind.FACT
    confidence: float = Field(1.0, ge=0, le=1)


class ImportBody(BaseModel):
    memories: list[MemoryImport] = Field(..., min_length=1, max_length=1000)


class TeamBody(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    name: str = Field("", max_length=120)


class TeamUpdateBody(BaseModel):
    name: str | None = Field(None, max_length=120)
    add_members: list[str] = Field(default_factory=list, max_length=200)
    remove_members: list[str] = Field(default_factory=list, max_length=200)
    add_admins: list[str] = Field(default_factory=list, max_length=50)
    remove_admins: list[str] = Field(default_factory=list, max_length=50)


class AgentBody(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    name: str = Field("", max_length=120)
    description: str = Field("", max_length=500)


class ApiKeyBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)


# ---------------------------------------------------------------- identity & system
@router.get("/me")
async def me(request: Request) -> Any:
    p = request.state.principal
    svc = service(request)
    teams = [t.to_dict() for t in await svc.teams() if p.email in t.members]
    return {"email": p.email, "tenant": p.tenant_id, "is_admin": p.is_admin, "via": p.via,
            "personal_tenant": p.tenant_id == p.email, "teams": teams,
            "agents": [a.to_dict() for a in await svc.agents() if a.owner == p.email]}


@router.get("/health")
async def health(request: Request) -> Any:
    return await request.app.state.engine.health()


@router.get("/describe")
async def describe(request: Request) -> Any:
    return request.app.state.engine.describe()


# ---------------------------------------------------------------- memories
@router.post("/memories")
async def remember(body: RememberBody, request: Request) -> Any:
    svc = service(request)
    scope = svc.scope(body.scope, body.session_id if body.scope == "session" and not body.scope_id else body.scope_id)
    source = "api_key" if request.state.principal.via == "api_key" else "api"
    m, decision = await svc.remember(scope=scope, key=body.key, content=body.content, kind=body.kind,
                                     confidence=body.confidence, session=body.session_id, review=body.review,
                                     source=source)
    return {"memory": memory_json(m), "requires_review": decision.status is MemoryStatus.PROPOSED,
            "reason": decision.reason}


@router.get("/memories")
async def list_memories(request: Request, scope: ScopeName | None = None, scope_id: str | None = None,
                        status: Literal["active", "proposed", "superseded", "rejected", "all"] = "active",
                        kind: MemoryKind | None = None, limit: int = 500) -> Any:
    svc = service(request)
    scopes = [svc.scope(scope, scope_id)] if scope else None
    statuses = None if status == "all" else [MemoryStatus(status)]
    rows = await svc.memories(scopes=scopes, statuses=statuses, kinds=[kind] if kind else None,
                              limit=max(1, min(limit, 2000)))
    return {"memories": [memory_json(m) for m in rows]}


@router.get("/memories/{memory_id}/history")
async def history(memory_id: str, request: Request) -> Any:
    return {"versions": [memory_json(m) for m in await service(request).history(memory_id)]}


@router.post("/memories/delete")
async def forget(body: IdsBody, request: Request) -> Any:
    receipt = await service(request).forget(body.ids)
    return {"deleted": list(receipt.memory_ids), "planes": dict(receipt.planes)}


@router.post("/recall")
async def recall(body: RecallBody, request: Request) -> Any:
    r = await service(request).recall(body.query, k=body.k, teams=body.teams, agents=body.agents,
                                      session=body.session_id, include_org=body.include_org, kinds=body.kinds)
    return recall_json(r)


@router.post("/feedback")
async def feedback(body: FeedbackBody, request: Request) -> Any:
    updated = await service(request).feedback(body.memory_ids, helpful=body.helpful)
    return {"updated": [m.id for m in updated]}


@router.get("/export")
async def export(request: Request) -> Any:
    rows = await service(request).memories(statuses=[MemoryStatus.ACTIVE], limit=10_000)
    return {"format": "everstate.memories.v1", "exported_at": time.time(),
            "memories": [{"scope": m.scope.level.value, "scope_id": m.scope.id, "key": m.key, "content": m.content,
                          "kind": m.kind.value, "confidence": m.confidence} for m in rows]}


@router.post("/import")
async def import_memories(body: ImportBody, request: Request) -> Any:
    svc = service(request)
    out = {"active": 0, "proposed": 0, "errors": []}
    for i, item in enumerate(body.memories):
        try:
            m, decision = await svc.remember(scope=svc.scope(item.scope, item.scope_id), key=item.key,
                                             content=item.content, kind=item.kind, confidence=item.confidence,
                                             source="import")
            out["proposed" if decision.status is MemoryStatus.PROPOSED else "active"] += 1
        except (Forbidden, ValueError) as exc:
            out["errors"].append({"index": i, "error": str(exc)})
    return out


# ---------------------------------------------------------------- review queue
@router.get("/proposals")
async def proposals(request: Request) -> Any:
    rows = await service(request).proposals()
    return {"proposals": [memory_json(m, can_review=can) for m, can in rows]}


@router.post("/proposals/promote")
async def promote(body: IdsBody, request: Request) -> Any:
    promoted = await service(request).promote(body.ids)
    done = {m.id for m in promoted}
    return {"promoted": [memory_json(m) for m in promoted], "skipped": [i for i in body.ids if i not in done]}


@router.post("/proposals/reject")
async def reject(body: IdsBody, request: Request) -> Any:
    return {"rejected": await service(request).reject(body.ids, body.reason)}


# ---------------------------------------------------------------- activity, sessions, consolidation
@router.post("/observe")
async def observe(body: ObserveBody, request: Request) -> Any:
    event = await service(request).observe(body.text, session=body.session_id, role=body.role)
    return {"event_id": event.id}


@router.get("/sessions")
async def sessions(request: Request, limit: int = 100) -> Any:
    return {"sessions": await service(request).sessions(limit=max(1, min(limit, 500)))}


@router.get("/sessions/{session_id}/events")
async def session_events(session_id: str, request: Request, limit: int = 500) -> Any:
    svc = service(request)
    events = await svc.session_events(session_id, limit=max(1, min(limit, 2000)))
    return {"events": [event_json(e, svc.email) for e in events]}


@router.post("/sessions/{session_id}/import")
async def import_transcript(session_id: str, body: ImportTranscriptBody, request: Request) -> Any:
    count, fmt = await service(request).import_transcript(session=session_id, content=body.content, fmt=body.format)
    return {"session_id": session_id, "turns": count, "format": fmt}


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str, request: Request) -> Any:
    return await service(request).forget_session(session_id)


def _consolidation_json(state: Any) -> dict[str, Any]:
    return {"proposals": [memory_json(p) for p in state.proposals], "rejected": state.rejected,
            "stats": state.stats, "model_id": state.model_id, "trace": dict(state.trace)}


@router.post("/sessions/{session_id}/end")
async def end_session(session_id: str, request: Request, body: EndSessionBody | None = None) -> Any:
    body = body or EndSessionBody()
    svc = service(request)
    state = await svc.consolidate([session_id], target=svc.scope(body.scope, body.scope_id),
                                  min_confidence=body.min_confidence)
    return _consolidation_json(state)


@router.post("/consolidate")
async def consolidate(body: ConsolidateBody, request: Request) -> Any:
    svc = service(request)
    state = await svc.consolidate(body.session_ids, target=svc.scope(body.scope, body.scope_id),
                                  min_confidence=body.min_confidence)
    return _consolidation_json(state)


@router.post("/chat")
async def chat(body: ChatBody, request: Request) -> Any:
    turn = await service(request).chat(session=body.session_id, message=body.message, mode=body.mode)
    return {"reply": turn.reply, "model_id": turn.model_id, "latency_ms": turn.latency_ms, "events": turn.events,
            "recall": recall_json(turn.recalled)}


@router.post("/research")
async def research(body: ResearchBody, request: Request) -> Any:
    """Recall first; on a miss ask the configured researcher. Findings return as sourced proposals."""
    svc = service(request)
    engine: Everstate = svc.es
    scopes = await svc.readable_scopes()
    result, proposals = await engine.recall_or_research(svc.tenant, svc.email, body.question, scopes=scopes,
                                                        target=svc.principal.user_scope)
    return {"answered_from_memory": not proposals and bool(result.memories), "recall": recall_json(result),
            "proposals": [memory_json(m) for m in proposals], "researcher": engine.rt.researcher.model_id}


# ---------------------------------------------------------------- directory
@router.get("/teams")
async def teams(request: Request) -> Any:
    return {"teams": [t.to_dict() for t in await service(request).teams()]}


@router.post("/teams")
async def create_team(body: TeamBody, request: Request) -> Any:
    return {"team": (await service(request).create_team(body.id, body.name)).to_dict()}


@router.patch("/teams/{team_id}")
async def update_team(team_id: str, body: TeamUpdateBody, request: Request) -> Any:
    team = await service(request).update_team(team_id, add_members=body.add_members, remove_members=body.remove_members,
                                              add_admins=body.add_admins, remove_admins=body.remove_admins,
                                              name=body.name)
    return {"team": team.to_dict()}


@router.delete("/teams/{team_id}")
async def delete_team(team_id: str, request: Request) -> Any:
    return {"deleted": await service(request).delete_team(team_id)}


@router.get("/agents")
async def agents(request: Request) -> Any:
    return {"agents": [a.to_dict() for a in await service(request).agents()]}


@router.post("/agents")
async def register_agent(body: AgentBody, request: Request) -> Any:
    return {"agent": (await service(request).register_agent(body.id, body.name, body.description)).to_dict()}


@router.delete("/agents/{agent_id}")
async def delete_agent(agent_id: str, request: Request) -> Any:
    return {"deleted": await service(request).delete_agent(agent_id)}


@router.get("/api-keys")
async def api_keys(request: Request) -> Any:
    return {"keys": [k.to_dict() for k in await service(request).api_keys()]}


@router.post("/api-keys")
async def create_api_key(body: ApiKeyBody, request: Request) -> Any:
    if request.state.principal.via == "api_key":
        raise Forbidden("API keys cannot mint new API keys; sign in to the console")
    key, secret = await service(request).create_api_key(body.name)
    return {"key": key.to_dict(), "secret": secret}


@router.delete("/api-keys/{key_id}")
async def revoke_api_key(key_id: str, request: Request) -> Any:
    return {"revoked": await service(request).revoke_api_key(key_id)}


@router.post("/admin/reindex")
async def reindex(request: Request) -> Any:
    p = request.state.principal
    if not p.is_admin:
        raise Forbidden("only tenant admins can rebuild the index")
    return {"indexed": await request.app.state.engine.reindex(p.tenant_id)}
