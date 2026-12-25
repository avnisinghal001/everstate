"""Everstate — governed long-term memory for AI agents.

Ports-and-adapters core: the engine depends only on `everstate.ports`; storage, vector
search, embeddings, LLMs, caches and event logs are pluggable adapters chosen by
configuration (`everstate.config.Settings`, profiles: local | redis | gcp).
"""

from everstate.config import Settings
from everstate.container import build_runtime
from everstate.domain import Memory, MemoryKind, MemoryStatus, RecallResult, Scope, ScopeLevel
from everstate.engine import Everstate
from everstate.policy import Action, Principal, authorize, principal_for
from everstate.registry import registry
from everstate.service import MemoryService, ServiceConfig

__version__ = "2.0.0"

__all__ = [
    "Action", "Everstate", "Memory", "MemoryKind", "MemoryService", "MemoryStatus", "Principal", "RecallResult",
    "Scope", "ScopeLevel", "ServiceConfig", "Settings", "authorize", "build_runtime", "principal_for", "registry",
    "__version__",
]
