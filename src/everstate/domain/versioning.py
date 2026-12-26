"""Atomic supersession: one pure planning function shared by every MemoryStore.

A store implements `write_versioned()` as

    inside one transaction / lock / WATCH:
        current = row with incoming.id (only needed when `expect` is set)
        active  = ACTIVE rows with the same (tenant, scope, key)
        outcome, rows = plan_versioned_write(incoming, active, current, expect)
        write rows

so the invariant "at most one ACTIVE memory per (tenant, scope, key)" holds under concurrent
writers on every backend, and the rules live in exactly one place.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .errors import Conflict
from .models import Memory, MemoryStatus


@dataclass(frozen=True, slots=True)
class VersionedWrite:
    """Outcome of one `write_versioned` call."""

    written: Memory | None                 # the row persisted for the incoming memory (None: duplicate)
    superseded: tuple[Memory, ...] = ()    # previously ACTIVE rows now SUPERSEDED
    duplicate: Memory | None = None        # existing row the write was a no-op for (see the rules)

    @property
    def result(self) -> Memory:
        """The memory a caller should see: the new row, or the existing identical one."""
        memory = self.written or self.duplicate
        assert memory is not None
        return memory


def plan_versioned_write(
    incoming: Memory,
    active: Sequence[Memory],
    current: Memory | None = None,
    expect: MemoryStatus | None = None,
) -> tuple[VersionedWrite, list[Memory]]:
    """Decide what to write. Pure: no I/O, deterministic, unit-tested on its own.

    incoming  the memory being written (a new row, or an existing proposal being promoted)
    active    ACTIVE rows with the same (tenant, scope, key), read inside the transaction
    current   the stored row with `incoming.id`, if any
    expect    precondition on `current.status` (e.g. PROPOSED when promoting)

    Rules
      * a precondition that does not hold raises Conflict (lost race, double promotion)
      * a new write (no `expect`) whose id is already stored is a no-op that returns the stored
        row, whatever its status: callers that derive ids from content (imports) get
        create-once semantics across concurrent writers and instances. The same id with different
        content raises Conflict
      * non-ACTIVE writes (proposals, rejections) never supersede anything
      * an ACTIVE write identical to an existing ACTIVE row is a no-op (dedupe); a promoted
        proposal that duplicates one is closed as REJECTED so the review queue drains
      * otherwise every other ACTIVE row becomes SUPERSEDED and the new row is version n+1
    """
    if expect is not None and (current is None or current.status is not expect):
        found = "missing" if current is None else current.status.value
        raise Conflict(f"memory {incoming.id} is {found}, expected {expect.value}")

    if expect is None and current is not None:
        if current.digest != incoming.digest:
            raise Conflict(f"memory {incoming.id} already exists with different content")
        return VersionedWrite(written=None, duplicate=current), []

    if incoming.status is not MemoryStatus.ACTIVE:
        return VersionedWrite(written=incoming), [incoming]

    others = [m for m in active if m.id != incoming.id and m.status is MemoryStatus.ACTIVE]
    same = next((m for m in others if m.digest == incoming.digest), None)
    if same is not None:
        if current is not None and current.status is MemoryStatus.PROPOSED:
            closed = current.evolve(status=MemoryStatus.REJECTED,
                                    metadata={**current.metadata, "reason": "duplicate of an active memory",
                                              "duplicate_of": same.id})
            return VersionedWrite(written=None, duplicate=same), [closed]
        return VersionedWrite(written=None, duplicate=same), []

    if not others:
        return VersionedWrite(written=incoming), [incoming]

    latest = max(others, key=lambda m: (m.version, m.updated_at))
    superseded = tuple(
        m.evolve(status=MemoryStatus.SUPERSEDED, metadata={**m.metadata, "superseded_by": incoming.id})
        for m in others
    )
    new = incoming.evolve(supersedes=latest.id, version=max(m.version for m in others) + 1,
                          updated_at=incoming.updated_at)
    return VersionedWrite(written=new, superseded=superseded), [*superseded, new]
