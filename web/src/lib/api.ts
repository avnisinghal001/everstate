import type {
  ActivityEvent,
  Agent,
  ApiKey,
  AuthConfig,
  AuthMe,
  ChatResponse,
  ConsolidationResult,
  Describe,
  Health,
  Me,
  Memory,
  MemoryKind,
  RecallResponse,
  ScopeLevel,
  SessionSummary,
  Team,
} from "./types";

/** A human-readable message for any thrown value (API errors carry the server's detail). */
export function errorMessage(cause: unknown): string {
  return cause instanceof Error ? cause.message : String(cause);
}

export class ApiError extends Error {
  status: number;
  detail: unknown;

  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

type Query = Record<string, string | number | boolean | null | undefined>;

function withQuery(path: string, query?: Query): string {
  if (!query) return path;
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value !== undefined && value !== null && value !== "") params.set(key, String(value));
  }
  const qs = params.toString();
  return qs ? `${path}?${qs}` : path;
}

function describeDetail(detail: unknown, status: number): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    // FastAPI validation errors: [{loc, msg}]
    return detail.map((d) => (d && typeof d === "object" && "msg" in d ? String((d as { msg: unknown }).msg) : String(d))).join("; ");
  }
  return detail ? JSON.stringify(detail) : `Request failed with status ${status}`;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body && typeof init.body === "string" && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  headers.set("Accept", "application/json");
  let response: Response;
  try {
    response = await fetch(path, { ...init, headers, credentials: "include" });
  } catch (cause) {
    throw new ApiError(0, "Cannot reach the Everstate service. Is the backend running?", cause);
  }
  if (response.status === 401) window.dispatchEvent(new CustomEvent("everstate:unauthorized"));
  const isJson = (response.headers.get("content-type") || "").includes("application/json");
  const payload = isJson ? await response.json().catch(() => null) : await response.text().catch(() => "");
  if (!response.ok) {
    const detail = payload && typeof payload === "object" && "detail" in payload ? (payload as { detail: unknown }).detail : payload;
    throw new ApiError(response.status, describeDetail(detail, response.status), detail);
  }
  return payload as T;
}

const post = <T,>(path: string, body?: unknown) =>
  request<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });
const patch = <T,>(path: string, body: unknown) => request<T>(path, { method: "PATCH", body: JSON.stringify(body) });
const del = <T,>(path: string) => request<T>(path, { method: "DELETE" });
const enc = encodeURIComponent;

export interface RememberInput {
  scope: ScopeLevel;
  scope_id?: string | null;
  key: string;
  content: string;
  kind: MemoryKind;
  confidence?: number;
  session_id?: string | null;
}

export interface RecallInput {
  query: string;
  k?: number;
  teams?: string[] | null;
  agents?: string[] | null;
  session_id?: string | null;
  include_org?: boolean;
}

export const api = {
  auth: {
    config: () => request<AuthConfig>("/api/auth/config"),
    me: () => request<AuthMe>("/api/auth/me"),
    session: (idToken: string, email?: string) => post<{ status: string; email: string }>("/api/auth/session", { idToken, email }),
    logout: () => post<{ status: string }>("/api/auth/logout"),
  },

  me: () => request<Me>("/api/v2/me"),
  health: () => request<Health>("/api/v2/health"),
  describe: () => request<Describe>("/api/v2/describe"),

  memories: {
    list: (query?: { scope?: ScopeLevel; scope_id?: string; status?: string; limit?: number }) =>
      request<{ memories: Memory[] }>(withQuery("/api/v2/memories", query)),
    remember: (body: RememberInput) =>
      post<{ memory: Memory; requires_review: boolean; reason: string }>("/api/v2/memories", body),
    history: (id: string) => request<{ versions: Memory[] }>(`/api/v2/memories/${enc(id)}/history`),
    forget: (ids: string[]) =>
      post<{ deleted: string[]; planes: Record<string, number>; incomplete: string[] }>("/api/v2/memories/delete", { ids }),
    feedback: (memory_ids: string[], helpful: boolean) => post<{ updated: string[] }>("/api/v2/feedback", { memory_ids, helpful }),
    export: () => request<{ format: string; memories: Array<Record<string, unknown>> }>("/api/v2/export"),
    import: (memories: Array<Record<string, unknown>>) =>
      post<{ active: number; proposed: number; errors: Array<{ index: number; error: string }> }>("/api/v2/import", { memories }),
  },

  recall: (body: RecallInput) => post<RecallResponse>("/api/v2/recall", body),

  proposals: {
    list: () => request<{ proposals: Memory[] }>("/api/v2/proposals"),
    promote: (ids: string[]) => post<{ promoted: Memory[]; skipped: string[] }>("/api/v2/proposals/promote", { ids }),
    reject: (ids: string[], reason = "") => post<{ rejected: number }>("/api/v2/proposals/reject", { ids, reason }),
  },

  sessions: {
    list: () => request<{ sessions: SessionSummary[] }>("/api/v2/sessions"),
    events: (id: string) => request<{ events: ActivityEvent[] }>(`/api/v2/sessions/${enc(id)}/events`),
    observe: (session_id: string, text: string, role: "user" | "assistant" | "tool" = "user") =>
      post<{ event_id: string }>("/api/v2/observe", { session_id, text, role }),
    importTranscript: (id: string, content: string, format: string) =>
      post<{ session_id: string; turns: number; format: string }>(`/api/v2/sessions/${enc(id)}/import`, { content, format }),
    remove: (id: string) => del<{ events: number; memories: number }>(`/api/v2/sessions/${enc(id)}`),
    consolidate: (session_ids: string[], target: { scope: ScopeLevel; scope_id?: string | null }, min_confidence = 0.6) =>
      post<ConsolidationResult>("/api/v2/consolidate", { session_ids, ...target, min_confidence }),
  },

  chat: (session_id: string, message: string, mode: "assistant" | "interview") =>
    post<ChatResponse>("/api/v2/chat", { session_id, message, mode }),

  teams: {
    list: () => request<{ teams: Team[] }>("/api/v2/teams"),
    create: (id: string, name: string) => post<{ team: Team }>("/api/v2/teams", { id, name }),
    update: (id: string, body: { add_members?: string[]; remove_members?: string[]; add_admins?: string[]; remove_admins?: string[] }) =>
      patch<{ team: Team }>(`/api/v2/teams/${enc(id)}`, body),
    remove: (id: string) => del<{ deleted: boolean }>(`/api/v2/teams/${enc(id)}`),
  },

  agents: {
    list: () => request<{ agents: Agent[] }>("/api/v2/agents"),
    create: (id: string, name: string, description: string) => post<{ agent: Agent }>("/api/v2/agents", { id, name, description }),
    remove: (id: string) => del<{ deleted: boolean }>(`/api/v2/agents/${enc(id)}`),
  },

  apiKeys: {
    list: () => request<{ keys: ApiKey[] }>("/api/v2/api-keys"),
    create: (name: string) => post<{ key: ApiKey; secret: string }>("/api/v2/api-keys", { name }),
    revoke: (id: string) => del<{ revoked: boolean }>(`/api/v2/api-keys/${enc(id)}`),
  },

  admin: {
    reindex: () => post<{ indexed: number }>("/api/v2/admin/reindex"),
  },
};

