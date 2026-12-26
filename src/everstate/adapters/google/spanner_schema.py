"""Spanner DDL for Everstate, as plain strings (no SDK import, so `everstate ddl` works anywhere)."""

from __future__ import annotations


def ddl(table: str = "EverstateMemories", vector_index: str = "EverstateMemoriesByEmbedding", dimensions: int = 768,
        *, events_table: str = "EverstateEvents", directory_table: str = "EverstateDirectory",
        ann: bool = False) -> list[str]:
    stmts = [
        f"""CREATE TABLE {table} (
  TenantId STRING(320) NOT NULL,
  MemoryId STRING(64) NOT NULL,
  ScopeKey STRING(640) NOT NULL,
  ScopeLevel STRING(16) NOT NULL,
  Kind STRING(16) NOT NULL,
  MemKey STRING(256) NOT NULL,
  Content STRING(MAX) NOT NULL,
  Confidence FLOAT64 NOT NULL,
  Status STRING(16) NOT NULL,
  Embedding ARRAY<FLOAT32>(vector_length=>{dimensions}),
  EmbeddingModel STRING(128),
  Doc JSON NOT NULL,
  CreatedAt TIMESTAMP NOT NULL,
  UpdatedAt TIMESTAMP NOT NULL,
  ExpiresAt TIMESTAMP,
  Supersedes STRING(64),
  Version INT64 NOT NULL,
) PRIMARY KEY (TenantId, MemoryId),
  ROW DELETION POLICY (OLDER_THAN(ExpiresAt, INTERVAL 0 DAY))""",
        f"CREATE INDEX {table}ByKey ON {table}(TenantId, ScopeKey, MemKey, Status)",
        f"CREATE INDEX {table}ByUpdated ON {table}(TenantId, UpdatedAt DESC)",
        f"""CREATE INDEX {table}ByScope ON {table}(TenantId, ScopeKey, Status)
  STORING (Kind, Embedding, EmbeddingModel, ExpiresAt)""",
        f"""CREATE TABLE {events_table} (
  TenantId STRING(320) NOT NULL,
  EventId STRING(64) NOT NULL,
  Ts TIMESTAMP NOT NULL,
  Kind STRING(64) NOT NULL,
  Actor STRING(320) NOT NULL,
  SessionId STRING(640),
  ScopeKey STRING(640),
  Payload JSON NOT NULL,
  ExpiresAt TIMESTAMP,
) PRIMARY KEY (TenantId, EventId),
  ROW DELETION POLICY (OLDER_THAN(ExpiresAt, INTERVAL 0 DAY))""",
        f"CREATE INDEX {events_table}ByActorSession ON {events_table}(TenantId, Actor, SessionId, Ts)",
        f"CREATE INDEX {events_table}ByTs ON {events_table}(TenantId, Ts DESC)",
        f"""CREATE TABLE {directory_table} (
  TenantId STRING(320) NOT NULL,
  Kind STRING(32) NOT NULL,
  Id STRING(128) NOT NULL,
  Doc JSON NOT NULL,
  UpdatedAt TIMESTAMP NOT NULL OPTIONS (allow_commit_timestamp = true),
) PRIMARY KEY (TenantId, Kind, Id)""",
    ]
    if ann:
        stmts.append(f"""CREATE VECTOR INDEX {vector_index} ON {table}(Embedding)
  STORING (ScopeKey, Kind, Status, ExpiresAt)
  WHERE Embedding IS NOT NULL
  OPTIONS (distance_type = 'COSINE')""")
    return stmts
