"""Authorization is a pure function: test it as a complete table (scope × action × role)."""

from __future__ import annotations

import itertools

import pytest

from everstate import Action, Scope, principal_for
from everstate.domain import MemoryStatus
from everstate.policy import Facts, authorize, resolve_tenant

ORG_DOMAINS = ["acme.com"]
ADA = principal_for("Ada@Acme.com", org_domains=ORG_DOMAINS)                       # member
BOSS = principal_for("boss@acme.com", org_domains=ORG_DOMAINS, admins=["boss@acme.com"])
EVE = principal_for("eve@globex.com", org_domains=["globex.com"])                  # other tenant
GMAIL = principal_for("someone@gmail.com", org_domains=ORG_DOMAINS)                # personal tenant

R, W, V, D, F = Action.READ, Action.WRITE, Action.REVIEW, Action.DELETE, Action.FEEDBACK
ALL = (R, W, V, D, F)


def test_identity_and_tenant_resolution():
    assert ADA.email == "ada@acme.com" and ADA.tenant_id == "acme.com" and not ADA.is_admin
    assert BOSS.is_admin
    # consumer domains never share a tenant (audit V2-03): each person gets a personal tenant
    assert GMAIL.tenant_id == "someone@gmail.com" and GMAIL.is_admin
    assert resolve_tenant("x@gmail.com", ORG_DOMAINS) != resolve_tenant("y@gmail.com", ORG_DOMAINS)
    # admin lists only matter inside an organisation the admin belongs to
    assert principal_for("boss@acme.com", org_domains=[], admins=["boss@acme.com"]).tenant_id == "boss@acme.com"
    with pytest.raises(ValueError):
        principal_for("not-an-email")


def test_session_keys_are_namespaced_and_validated():
    assert ADA.session_key("chat-1") == "ada@acme.com/chat-1"
    assert ADA.owns_session_key("ada@acme.com/chat-1") and not ADA.owns_session_key("eve@globex.com/chat-1")
    for bad in ("", "a/b", "x" * 129, "line\nbreak"):
        with pytest.raises(ValueError):
            ADA.session_key(bad)


def _matrix(principal, scope, facts=Facts()):
    return {a: authorize(principal, a, scope, facts) for a in ALL}


def test_user_scope_only_self():
    own = _matrix(ADA, ADA.user_scope)
    assert all(own.values()) and own[W].status is MemoryStatus.ACTIVE
    for p in (BOSS, EVE, GMAIL):                       # not even a tenant admin reads another user's memory
        assert not any(_matrix(p, ADA.user_scope).values())


def test_session_scope_only_owner():
    scope = ADA.session_scope("s1")
    assert all(_matrix(ADA, scope).values()) and authorize(ADA, W, scope).status is MemoryStatus.ACTIVE
    assert not any(_matrix(BOSS, scope).values())
    assert not any(_matrix(ADA, Scope.parse("session:eve@globex.com/s1")).values())


def test_org_scope():
    org = ADA.org_scope
    member, admin = _matrix(ADA, org), _matrix(BOSS, org)
    assert member[R] and member[F] and member[W] and not member[V] and not member[D]
    assert member[W].status is MemoryStatus.PROPOSED                  # members only propose
    assert all(admin.values()) and admin[W].status is MemoryStatus.PROPOSED   # admins too: review is explicit
    assert not any(_matrix(EVE, org).values())                        # another tenant's org
    assert not any(_matrix(ADA, Scope.parse("org:globex.com")).values())


def test_team_scope():
    team = Scope.parse("team:payments")
    outsider = _matrix(ADA, team)
    member = _matrix(ADA, team, Facts(team_member=True))
    team_admin = _matrix(ADA, team, Facts(team_member=True, team_admin=True))
    tenant_admin = _matrix(BOSS, team)
    assert not any(outsider.values())
    assert member[R] and member[F] and member[W] and not member[V] and not member[D]
    assert member[W].status is MemoryStatus.PROPOSED
    assert all(team_admin.values())
    assert tenant_admin[R] and tenant_admin[V] and tenant_admin[D] and not tenant_admin[W]   # not a member


def test_agent_scope():
    agent = Scope.parse("agent:reviewer")
    owner = _matrix(ADA, agent, Facts(agent_owner=True))
    stranger = _matrix(ADA, agent)
    admin = _matrix(BOSS, agent)
    assert all(owner.values()) and owner[W].status is MemoryStatus.PROPOSED
    assert not any(stranger.values())
    assert admin[R] and admin[V] and admin[D] and not admin[W]


def test_every_cell_has_a_reason():
    scopes = [ADA.user_scope, ADA.session_scope("s"), ADA.org_scope, Scope.parse("team:t"), Scope.parse("agent:a")]
    facts = [Facts(), Facts(team_member=True), Facts(team_admin=True), Facts(agent_owner=True)]
    for p, s, a, f in itertools.product((ADA, BOSS, EVE, GMAIL), scopes, ALL, facts):
        d = authorize(p, a, s, f)
        assert d.reason, (p.email, s.key, a)
        assert (d.status is not None) == (d.allowed and a is W), (p.email, s.key, a, d)
