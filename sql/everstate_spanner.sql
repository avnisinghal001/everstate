-- Everstate schema for Cloud Spanner. Generated: PYTHONPATH=src python -m everstate ddl
-- Exact KNN over the covering ByScope index works on every edition. Add the ANN vector index
-- (python -m everstate ddl --ann) only on Enterprise edition. Embedding length must equal
-- EVERSTATE_EMBED_DIMENSIONS (default 768).

CREATE TABLE EverstateMemories (
  TenantId STRING(320) NOT NULL,
  MemoryId STRING(64) NOT NULL,
  ScopeKey STRING(640) NOT NULL,
  ScopeLevel STRING(16) NOT NULL,
  Kind STRING(16) NOT NULL,
  MemKey STRING(256) NOT NULL,
  Content STRING(MAX) NOT NULL,
  Confidence FLOAT64 NOT NULL,
  Status STRING(16) NOT NULL,
  Embedding ARRAY<FLOAT32>(vector_length=>768),
  EmbeddingModel STRING(128),
  Doc JSON NOT NULL,
  CreatedAt TIMESTAMP NOT NULL,
  UpdatedAt TIMESTAMP NOT NULL,
  ExpiresAt TIMESTAMP,
  Supersedes STRING(64),
  Version INT64 NOT NULL,
) PRIMARY KEY (TenantId, MemoryId),
  ROW DELETION POLICY (OLDER_THAN(ExpiresAt, INTERVAL 0 DAY));

CREATE INDEX EverstateMemoriesByKey ON EverstateMemories(TenantId, ScopeKey, MemKey, Status);

CREATE INDEX EverstateMemoriesByUpdated ON EverstateMemories(TenantId, UpdatedAt DESC);

CREATE INDEX EverstateMemoriesByScope ON EverstateMemories(TenantId, ScopeKey, Status)
  STORING (Kind, Embedding, EmbeddingModel, ExpiresAt);

CREATE TABLE EverstateEvents (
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
  ROW DELETION POLICY (OLDER_THAN(ExpiresAt, INTERVAL 0 DAY));

CREATE INDEX EverstateEventsByActorSession ON EverstateEvents(TenantId, Actor, SessionId, Ts);

CREATE INDEX EverstateEventsByTs ON EverstateEvents(TenantId, Ts DESC);

CREATE TABLE EverstateDirectory (
  TenantId STRING(320) NOT NULL,
  Kind STRING(32) NOT NULL,
  Id STRING(128) NOT NULL,
  Doc JSON NOT NULL,
  UpdatedAt TIMESTAMP NOT NULL OPTIONS (allow_commit_timestamp = true),
) PRIMARY KEY (TenantId, Kind, Id);

