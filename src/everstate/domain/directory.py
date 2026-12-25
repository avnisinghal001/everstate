"""Directory records: the facts authorization depends on.

Teams have members and admins; agents have an owner; API keys belong to one person.
They are stored through the generic `Directory` port as JSON documents.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Mapping

TEAM = "team"
AGENT = "agent"
API_KEY = "api_key"

# API keys are looked up before the tenant is known, so they live in a reserved partition.
GLOBAL_TENANT = "__everstate__"
API_KEY_PREFIX = "es_"

_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def valid_id(raw: str) -> str:
    ident = raw.strip().lower()
    if not _ID.match(ident):
        raise ValueError("ids are 1-64 chars: lowercase letters, digits, '.', '_' or '-'")
    return ident


@dataclass(frozen=True, slots=True)
class Team:
    id: str
    name: str
    members: frozenset[str] = frozenset()   # emails; admins are always members
    admins: frozenset[str] = frozenset()
    created_by: str = ""
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "members": sorted(self.members), "admins": sorted(self.admins),
                "created_by": self.created_by, "created_at": self.created_at}

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Team":
        admins = frozenset(raw.get("admins") or ())
        return cls(id=str(raw["id"]), name=str(raw.get("name") or raw["id"]),
                   members=frozenset(raw.get("members") or ()) | admins, admins=admins,
                   created_by=str(raw.get("created_by", "")), created_at=float(raw.get("created_at", time.time())))


@dataclass(frozen=True, slots=True)
class Agent:
    id: str
    name: str
    owner: str
    description: str = ""
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "owner": self.owner, "description": self.description,
                "created_at": self.created_at}

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Agent":
        return cls(id=str(raw["id"]), name=str(raw.get("name") or raw["id"]), owner=str(raw["owner"]),
                   description=str(raw.get("description", "")), created_at=float(raw.get("created_at", time.time())))


@dataclass(frozen=True, slots=True)
class ApiKey:
    """Only the SHA-256 of the secret is stored; the secret is shown once at creation."""

    id: str              # sha256(secret)
    email: str
    name: str
    prefix: str          # first characters of the secret, for display
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "email": self.email, "name": self.name, "prefix": self.prefix,
                "created_at": self.created_at}

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "ApiKey":
        return cls(id=str(raw["id"]), email=str(raw["email"]), name=str(raw.get("name", "")),
                   prefix=str(raw.get("prefix", "")), created_at=float(raw.get("created_at", time.time())))

    @staticmethod
    def hash(secret: str) -> str:
        return hashlib.sha256(secret.encode()).hexdigest()

    @classmethod
    def issue(cls, email: str, name: str) -> tuple["ApiKey", str]:
        secret = API_KEY_PREFIX + secrets.token_urlsafe(32)
        return cls(id=cls.hash(secret), email=email, name=name, prefix=secret[:10]), secret
