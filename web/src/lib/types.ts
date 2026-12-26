/* Types for the Everstate /api/v2 contract (src/everstate/api/routes.py). */

export type ScopeLevel = "org" | "team" | "agent" | "user" | "session";
export type MemoryKind = "fact" | "preference" | "guardrail" | "procedure" | "episode";
export type MemoryStatus = "proposed" | "active" | "superseded" | "rejected";

export interface AuthConfig {
  apiKey?: string;
  authDomain?: string;
  projectId?: string;
  appId?: string;
  messagingSenderId?: string;
  storageBucket?: string;
  firebaseEnabled?: boolean;
  isLocalDev?: boolean;
  allowedEmailDomains?: string;
}

export interface AuthMe {
  authenticated: boolean;
  email: string | null;
  tenant?: string;
  is_admin?: boolean;
  via?: string;
}

export interface Team {
  id: string;
  name: string;
  members: string[];
  admins: string[];
  created_by: string;
  created_at: number;
}

export interface Agent {
  id: string;
  name: string;
  owner: string;
  description: string;
  created_at: number;
}

export interface Me {
  email: string;
  tenant: string;
  is_admin: boolean;
  via: string;
  personal_tenant: boolean;
  teams: Team[];
  agents: Agent[];
}

export interface Provenance {
  source: string;
  actor: string;
  session_id: string | null;
  event_ids: string[];
  model_id: string | null;
}

export interface Memory {
  id: string;
  scope: string;
  scope_id?: string;
  kind: MemoryKind;
  key: string;
  content: string;
  confidence: number;
  status: MemoryStatus;
  embedding_model: string | null;
  metadata: Record<string, unknown> & {
    utility?: { helpful?: number; unhelpful?: number };
    evidence?: string;
    reason?: string;
    promoted_by?: string;
  };
  provenance: Provenance;
  created_at: number;
  updated_at: number;
  supersedes: string | null;
  version: number;
  expires_at: number | null;
  can_review?: boolean;
}

export interface ScoredMemory {
  memory: Memory;
  score: number;
  components: Record<string, number>;
}

export interface RecallResponse {
  memories: ScoredMemory[];
  suppressed: Array<{ memory_id: string; key: string; winner_id: string; reason: string }>;
  context: string;
  latency_ms: number;
  cache_hit: boolean;
  /** Work done by this call only: a cache hit reports cache_lookup + cache_validate, not the original pipeline. */
  trace: { stages_ms?: Record<string, number>; candidates?: number; hydrated?: number; validated?: number };
}

export interface ActivityEvent {
  id: string;
  kind: string;
  actor: string;
  scope: string | null;
  session_id: string | null;
  payload: { text?: string; role?: string; source?: string; [key: string]: unknown };
  ts: number;
  expires_at: number | null;
}

export interface SessionSummary {
  session_id: string;
  events: number;
  first_ts: number;
  last_ts: number;
  preview: string;
  consolidated_at: number | null;
  pending_events: number;
}

export interface Rejection {
  key?: string;
  kind?: string;
  content?: string;
  evidence?: string;
  confidence?: number;
  reason: string;
}

export interface ConsolidationResult {
  proposals: Memory[];
  rejected: Rejection[];
  stats: { events: number; sessions: number; by_role: Record<string, number>; chars: number };
  model_id: string | null;
  trace: Record<string, number>;
}

export interface ChatResponse {
  reply: string;
  model_id: string;
  latency_ms: number;
  events: string[];
  recall: RecallResponse;
}

export interface ApiKey {
  id: string;
  email: string;
  name: string;
  prefix: string;
  created_at: number;
}

/** POST /api/v2/import. `stopped` is set when an infrastructure error ended the request early:
 * items before `stopped.index` were committed, and retrying skips them as `unchanged`. */
export interface ImportResult {
  active: number;
  proposed: number;
  unchanged: number;
  /** Items not written because a later item in the same request targets the same (scope, key). */
  replaced_in_file: number;
  errors: Array<{ index: number; error: string }>;
  stopped: { index: number; error: string } | null;
}

export interface Describe {
  adapters: Record<string, string>;
  /** Every port refused on Cloud Run: the union of non_durable, a per-process cache and stand_ins. */
  ephemeral: Record<string, string>;
  /** Ports whose data is lost when the server restarts. */
  non_durable: Record<string, string>;
  /** Model ports served by a stand-in (rule-based LLM, hashing embedder). Data is not affected. */
  stand_ins: Record<string, string>;
  embedding: { model: string; dimensions: number };
  llm: string;
  pipelines: string[];
  consolidation_prompt: string;
  /** Scoring weights, plus the relevance floor and whether it is calibrated for the embedding model. */
  recall_weights: Record<string, number> & { min_similarity_source?: string };
}

export type Health = Record<string, unknown> & { ok: boolean; ephemeral?: Record<string, string> };

export interface ChatMessage {
  id: string;
  role: "user" | "assistant" | "system";
  text: string;
  meta?: string;
  at: number;
}
