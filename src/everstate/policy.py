"""Who may do what to which memory scope. Pure: no I/O, exhaustively testable as a table.

Identity
--------
Principal   an authenticated person: verified email, the tenant it resolves to, and whether
            it administers that tenant. The tenant always comes from identity, never input.

Tenant resolution (secure by default)
  * email domain listed in EVERSTATE_ORG_DOMAINS  -> tenant = that domain (a shared organisation)
  * anything else (gmail.com, outlook.com, ...)    -> tenant = the email itself (personal tenant)
  * tenant admins: EVERSTATE_ADMINS emails for an organisation; the owner of a personal tenant

Rules
-----
scope           read/feedback        write               review (promote/reject)     delete
user:<self>     yes                  ACTIVE              yes                         yes
session:<self>/ yes                  ACTIVE (TTL)        yes                         yes
team:<t>        members              members: PROPOSED   team admins, tenant admins  team admins, tenant admins
agent:<a>       owner, tenant admin  owner: PROPOSED     owner, tenant admins        owner, tenant admins
org:<tenant>    every member         PROPOSED            tenant admins               tenant admins
anything else   no                   no                  no                          no

Writes to shared scopes are quarantined as PROPOSED for everyone, admins included: a shared
memory becomes recallable only through an explicit, attributable review step (OWASP ASI06).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Iterable

from everstate.domain import MemoryStatus, Scope, ScopeLevel


class Action(str, Enum):
    READ = "read"
    WRITE = "write"
    REVIEW = "review"
    DELETE = "delete"
    FEEDBACK = "feedback"


@dataclass(frozen=True, slots=True)
class Principal:
    email: str
    tenant_id: str
    is_admin: bool = False      # administers `tenant_id`
    via: str = "session"        # how the caller authenticated: session | api_key | dev | agent

    @property
    def user_scope(self) -> Scope:
        return Scope(ScopeLevel.USER, self.email)

    @property
    def org_scope(self) -> Scope:
        return Scope(ScopeLevel.ORG, self.tenant_id)

    def session_scope(self, client_session_id: str) -> Scope:
        return Scope(ScopeLevel.SESSION, self.session_key(client_session_id))

    def session_key(self, client_session_id: str) -> str:
        """Server-side session namespace: a caller can never name another user's session."""
        sid = client_session_id.strip()
        if not sid or len(sid) > 128 or any(ch in sid for ch in "/\n\r\t"):
            raise ValueError("session ids are 1-128 characters without '/' or whitespace control characters")
        return f"{self.email}/{sid}"

    def owns_session_key(self, session_key: str) -> bool:
        return session_key.startswith(f"{self.email}/")


@dataclass(frozen=True, slots=True)
class Facts:
    """Directory facts about the principal relative to one scope (loaded by the service)."""

    team_member: bool = False
    team_admin: bool = False
    agent_owner: bool = False


@dataclass(frozen=True, slots=True)
class Decision:
    allowed: bool
    reason: str
    status: MemoryStatus | None = None   # for WRITE: the status the memory is stored with

    def __bool__(self) -> bool:
        return self.allowed


def _deny(reason: str) -> Decision:
    return Decision(False, reason)


def _allow(reason: str, status: MemoryStatus | None = None) -> Decision:
    return Decision(True, reason, status)


def normalize_email(email: str) -> str:
    return email.strip().lower()


def resolve_tenant(email: str, org_domains: Iterable[str]) -> str:
    email = normalize_email(email)
    domain = email.rsplit("@", 1)[-1]
    return domain if domain in {d.strip().lower().lstrip("@") for d in org_domains if d.strip()} else email


def principal_for(email: str, *, org_domains: Iterable[str] = (), admins: Iterable[str] = (),
                  via: str = "session") -> Principal:
    email = normalize_email(email)
    if "@" not in email or email.startswith("@") or email.endswith("@"):
        raise ValueError("a principal needs a verified email address")
    tenant = resolve_tenant(email, org_domains)
    is_admin = tenant == email or email in {normalize_email(a) for a in admins if a.strip()}
    return Principal(email=email, tenant_id=tenant, is_admin=is_admin, via=via)


def authorize(p: Principal, action: Action, scope: Scope, facts: Facts = Facts()) -> Decision:
    level = scope.level
    if level is ScopeLevel.USER:
        if scope.id != p.email:
            return _deny("another user's memories")
        return _allow("own memory", MemoryStatus.ACTIVE if action is Action.WRITE else None)

    if level is ScopeLevel.SESSION:
        if not p.owns_session_key(scope.id):
            return _deny("another user's session")
        return _allow("own session", MemoryStatus.ACTIVE if action is Action.WRITE else None)

    if level is ScopeLevel.ORG:
        if scope.id != p.tenant_id:
            return _deny("another organisation")
        if action in (Action.READ, Action.FEEDBACK):
            return _allow("organisation member")
        if action is Action.WRITE:
            return _allow("organisation memory is reviewed before it is shared", MemoryStatus.PROPOSED)
        return _allow("tenant admin") if p.is_admin else _deny("only tenant admins review or delete organisation memory")

    if level is ScopeLevel.TEAM:
        member = facts.team_member or facts.team_admin
        manager = facts.team_admin or p.is_admin
        if action in (Action.READ, Action.FEEDBACK):
            return _allow("team member") if member or p.is_admin else _deny("not a member of this team")
        if action is Action.WRITE:
            return (_allow("team memory is reviewed before it is shared", MemoryStatus.PROPOSED) if member
                    else _deny("not a member of this team"))
        return _allow("team admin") if manager else _deny("only team admins review or delete team memory")

    if level is ScopeLevel.AGENT:
        owner = facts.agent_owner
        if action in (Action.READ, Action.FEEDBACK):
            return _allow("agent owner") if owner or p.is_admin else _deny("not this agent's owner")
        if action is Action.WRITE:
            return (_allow("agent memory is reviewed before it is used", MemoryStatus.PROPOSED) if owner
                    else _deny("not this agent's owner"))
        return _allow("agent owner") if owner or p.is_admin else _deny("only the owner or a tenant admin may do this")

    return _deny("unknown scope")  # pragma: no cover - ScopeLevel is exhaustive
