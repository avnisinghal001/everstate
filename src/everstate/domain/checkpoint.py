"""Consolidation checkpoints: which observations of one (actor, session) were already processed,
and who is processing it right now. Pure functions; the engine applies them through the atomic
`Directory.update`, so every backend gets compare-and-set semantics.

Cursor
    Events are totally ordered by (ts, id). The checkpoint stores the highest processed
    timestamp (`cursor_ts`) and the ids processed in the trailing `SKEW_SECONDS` window
    (`recent`). A run re-reads from `cursor_ts - SKEW_SECONDS` and drops ids in `recent`, so
        * events sharing a timestamp across batch boundaries are neither skipped nor repeated;
        * an event whose timestamp is up to SKEW_SECONDS older than the cursor (clock skew
          between service instances, late commits) is still processed exactly once.
    Older-than-window late arrivals are the one case a timestamp cursor cannot see.

Lease
    A run claims the checkpoint with a random token before reading events and must still hold
    it to advance the cursor. A second concurrent run for the same session gets `Conflict`.
    A crashed run's lease expires after `lease_seconds`, after which the next run proceeds.
    Failed runs release the lease without moving the cursor, so their events are retried.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from .errors import Conflict
from .models import Event

CHECKPOINT_KIND = "consolidation_checkpoint"
SKEW_SECONDS = 5.0


def checkpoint_id(actor: str, session_id: str | None) -> str:
    return hashlib.sha256(f"{actor}\x00{session_id or '*'}".encode()).hexdigest()[:48]


@dataclass(frozen=True, slots=True)
class Checkpoint:
    session_id: str | None
    cursor_ts: float | None = None
    recent: Mapping[str, float] = field(default_factory=dict)   # event id -> ts, within the skew window

    @classmethod
    def from_doc(cls, session_id: str | None, doc: Mapping[str, Any] | None) -> "Checkpoint":
        doc = doc or {}
        cursor = doc.get("cursor_ts")
        return cls(session_id, float(cursor) if cursor is not None else None,
                   {str(k): float(v) for k, v in (doc.get("recent") or {}).items()})

    @property
    def since_ts(self) -> float | None:
        """Exclusive lower bound to read from (every unprocessed event in reach is after it)."""
        return None if self.cursor_ts is None else self.cursor_ts - SKEW_SECONDS

    def select(self, candidates: Iterable[Event], limit: int) -> list[Event]:
        """The next `limit` unprocessed events in (ts, id) order."""
        fresh = (e for e in candidates if e.id not in self.recent
                 and (self.since_ts is None or e.ts > self.since_ts))
        return sorted(fresh, key=lambda e: (e.ts, e.id))[:limit]

    def advance(self, processed: Iterable[Event]) -> "Checkpoint":
        batch = list(processed)
        if not batch:
            return self
        cursor = max([e.ts for e in batch] + ([self.cursor_ts] if self.cursor_ts is not None else []))
        recent = {**self.recent, **{e.id: e.ts for e in batch}}
        return Checkpoint(self.session_id, cursor, {i: ts for i, ts in recent.items() if ts >= cursor - SKEW_SECONDS})


def claim(doc: Mapping[str, Any] | None, *, session_id: str | None, actor: str, token: str,
          lease_seconds: float, now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    current = dict(doc or {"session_id": session_id, "actor": actor, "cursor_ts": None, "recent": {}})
    lease = current.get("lease")
    if lease and float(lease.get("expires_at", 0)) > now and lease.get("token") != token:
        raise Conflict("this session is already being consolidated; retry when the running consolidation finishes")
    current["lease"] = {"token": token, "expires_at": now + lease_seconds}
    return current


def commit(doc: Mapping[str, Any] | None, *, token: str, checkpoint: Checkpoint) -> dict[str, Any]:
    if doc is None or (doc.get("lease") or {}).get("token") != token:
        raise Conflict("the consolidation lease expired and was taken over; this run's checkpoint was not saved")
    return {**doc, "cursor_ts": checkpoint.cursor_ts, "recent": dict(checkpoint.recent), "lease": None,
            "updated_at": time.time()}


def release(doc: Mapping[str, Any] | None, *, token: str) -> dict[str, Any] | None:
    if doc is None:
        return None
    if (doc.get("lease") or {}).get("token") == token:
        return {**doc, "lease": None}
    return dict(doc)
