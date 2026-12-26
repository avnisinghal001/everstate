import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api, errorMessage } from "../lib/api";
import { useResource } from "../lib/hooks";
import { useToast, useWorkspace } from "../app/Providers";
import { cn, formatNumber, timeAgo, truncate } from "../lib/utils";
import type { ChatMessage, ConsolidationResult, RecallResponse, ScopeLevel } from "../lib/types";
import { Icon } from "../components/Icon";
import {
  Banner,
  Button,
  EmptyState,
  Field,
  Input,
  PageHeader,
  Segmented,
  Select,
  Spinner,
  Tag,
  Textarea,
} from "../components/ui";
import { MemoryCard, ScopeTag } from "../studio/shared";
import { ReviewQueue } from "../studio/panels/ReviewPanel";

type Stage = "capture" | "activity" | "extract" | "review" | "recall";
type CaptureMode = "chat" | "import";

const STAGES: Array<{ value: Stage; label: string; icon: "message" | "activity" | "sparkles" | "checklist" | "search"; copy: string }> = [
  { value: "capture", label: "Capture", icon: "message", copy: "Talk to the assistant or import a transcript" },
  { value: "activity", label: "Activity", icon: "activity", copy: "Every recorded turn, per session" },
  { value: "extract", label: "Consolidate", icon: "sparkles", copy: "Turn sessions into grounded memory proposals" },
  { value: "review", label: "Review", icon: "checklist", copy: "Approve or reject proposals before agents use them" },
  { value: "recall", label: "Recall", icon: "search", copy: "Ask what Everstate remembers, with the full trace" },
];


function MessageList({ messages, loading }: { messages: ChatMessage[]; loading: boolean }) {
  const endRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end", behavior: "smooth" });
  }, [messages.length, loading]);
  return (
    <div className="chat-scroll">
      {messages.map((m) => (
        <div key={m.id} className={cn("msg", m.role === "user" && "user")}>
          <div className="msg-meta">
            <span>{m.role === "user" ? "You" : m.role === "assistant" ? "Assistant" : "System"}</span>
            {m.meta ? <Tag>{m.meta}</Tag> : null}
          </div>
          <div className="msg-bubble" style={{ whiteSpace: "pre-wrap" }}>{m.text}</div>
        </div>
      ))}
      {loading ? (
        <div className="msg">
          <div className="msg-meta">Assistant</div>
          <div className="msg-bubble row" style={{ gap: 7, color: "var(--fg-muted)" }}>
            <span className="spinner" style={{ width: 13, height: 13 }} />
            Thinking…
          </div>
        </div>
      ) : null}
      <div ref={endRef} />
    </div>
  );
}

/* ------------------------------------------------------------------ capture */

function CaptureStage({ onCaptured }: { onCaptured: () => void }) {
  const { sessionId, newSession } = useWorkspace();
  const { toast } = useToast();
  const [mode, setMode] = useState<CaptureMode>("chat");
  const [chatMode, setChatMode] = useState<"assistant" | "interview">("assistant");
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [lastRecall, setLastRecall] = useState<RecallResponse | null>(null);
  const [draft, setDraft] = useState("");
  const [thinking, setThinking] = useState(false);
  const [uploadText, setUploadText] = useState("");
  const [uploadFormat, setUploadFormat] = useState("auto");
  const [uploadSession, setUploadSession] = useState(`import-${Date.now().toString(36)}`);
  const [busy, setBusy] = useState(false);

  const history = useResource(() => api.sessions.events(sessionId), [sessionId]);
  useEffect(() => {
    const events = history.data?.events ?? [];
    setMessages(
      events.map((e) => ({
        id: e.id,
        role: e.payload.role === "assistant" ? "assistant" : "user",
        text: String(e.payload.text ?? ""),
        meta: e.payload.source === "import" ? "imported" : undefined,
        at: e.ts * 1000,
      })),
    );
  }, [history.data]);

  const send = async () => {
    const text = draft.trim();
    if (!text || thinking) return;
    setMessages((prev) => [...prev, { id: `u-${Date.now()}`, role: "user", text, at: Date.now() }]);
    setDraft("");
    setThinking(true);
    try {
      const data = await api.chat(sessionId, text, chatMode);
      setLastRecall(data.recall);
      setMessages((prev) => [
        ...prev,
        { id: `a-${Date.now()}`, role: "assistant", text: data.reply, meta: `${data.model_id} · ${Math.round(data.latency_ms)}ms`, at: Date.now() },
      ]);
      onCaptured();
    } catch (cause) {
      setMessages((prev) => [...prev, { id: `e-${Date.now()}`, role: "system", text: errorMessage(cause), meta: "Error", at: Date.now() }]);
    } finally {
      setThinking(false);
    }
  };

  const importTranscript = async () => {
    if (busy) return;                            // one import at a time
    if (!uploadText.trim()) {
      toast("error", "Nothing to import", "Paste a transcript or choose a file first.");
      return;
    }
    setBusy(true);
    try {
      const data = await api.sessions.importTranscript(uploadSession.trim(), uploadText, uploadFormat);
      toast("success", "Transcript imported", `${data.turns} turns (${data.format}) in session ${data.session_id}`);
      setUploadText("");
      onCaptured();
    } catch (cause) {
      // The text is kept: retrying is safe, turns already stored by this import are skipped.
      toast("error", "Import failed", `${errorMessage(cause)}. Retrying is safe: turns already imported are skipped.`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="chat-layout">
      <div className="surface" style={{ overflow: "hidden" }}>
        <div className="surface-head">
          <div>
            <h3>{mode === "chat" ? "Live chat" : "Import a transcript"}</h3>
            <p>
              {mode === "chat"
                ? `Recorded in session ${sessionId}. The assistant reads memory but never writes it; consolidate the session to extract memories.`
                : "JSON, JSONL or plain text (user: / assistant: lines). Turns become observations in a session."}
            </p>
          </div>
          <Segmented
            ariaLabel="Capture source"
            value={mode}
            onChange={setMode}
            options={[
              { value: "chat", label: "Chat", icon: "message" },
              { value: "import", label: "Import", icon: "upload" },
            ]}
          />
        </div>
        {mode === "chat" ? (
          <>
            <div style={{ display: "flex", flexDirection: "column", minBlockSize: 420 }}>
              {history.loading && messages.length === 0 ? (
                <Spinner label="Loading session" />
              ) : messages.length === 0 ? (
                <EmptyState
                  icon="message"
                  title="Start the conversation"
                  copy={chatMode === "interview"
                    ? "Interview mode asks you one question at a time to build your memory profile."
                    : "Tell the assistant how you work: a preference, a rule, a fact about you."}
                />
              ) : (
                <MessageList messages={messages} loading={thinking} />
              )}
            </div>
            <div className="prompt-chips">
              {["My favorite language is Python.", "Always run the tests before merging.", "I prefer using uv for packaging.", "What do you know about me?"].map((p) => (
                <button key={p} className="prompt-chip" onClick={() => setDraft(p)}>{p}</button>
              ))}
            </div>
            <div className="chat-composer">
              <textarea
                value={draft}
                placeholder={chatMode === "interview" ? "Answer the question, or say hi to start…" : "Message the assistant…"}
                onChange={(event) => setDraft(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" && !event.shiftKey) {
                    event.preventDefault();
                    void send();
                  }
                }}
              />
              <Button variant="primary" icon="arrowUp" onClick={send} loading={thinking} aria-label="Send" />
            </div>
          </>
        ) : (
          <div className="surface-body stack">
            <div className="form-grid">
              <Field label="Session id" hint="Turns are added to this session (yours only).">
                <Input value={uploadSession} onChange={(event) => setUploadSession(event.target.value)} />
              </Field>
              <Field label="Format">
                <Select value={uploadFormat} onChange={(event) => setUploadFormat(event.target.value)}>
                  <option value="auto">Auto-detect</option>
                  <option value="json">JSON</option>
                  <option value="jsonl">JSONL</option>
                  <option value="text">Plain text</option>
                </Select>
              </Field>
            </div>
            <Field label="Transcript">
              <Textarea rows={12} value={uploadText} onChange={(event) => setUploadText(event.target.value)}
                placeholder={'user: My favorite language is Python.\nassistant: Noted!'} />
            </Field>
            <div className="row-between">
              <input
                type="file"
                accept=".json,.jsonl,.txt,.md"
                onChange={async (event) => {
                  const file = event.target.files?.[0];
                  if (file) setUploadText(await file.text());
                }}
              />
              <Button variant="primary" icon="upload" onClick={importTranscript} loading={busy}>Import turns</Button>
            </div>
          </div>
        )}
      </div>

      <div className="stack">
        <div className="surface surface-pad stack">
          <div className="row-between">
            <strong>Session</strong>
            <Button size="sm" icon="refresh" onClick={() => { newSession(); setLastRecall(null); }}>New</Button>
          </div>
          <span className="mono" style={{ fontSize: "var(--text-caption-1)" }}>{sessionId}</span>
          <Segmented
            ariaLabel="Assistant mode"
            value={chatMode}
            onChange={setChatMode}
            options={[
              { value: "assistant", label: "Assistant", icon: "message" },
              { value: "interview", label: "Interview", icon: "userCheck" },
            ]}
          />
        </div>
        <div className="surface surface-pad stack">
          <strong>Memory used in the last reply</strong>
          {lastRecall && lastRecall.memories.length ? (
            lastRecall.memories.map((sm) => (
              <div key={sm.memory.id} className="stack" style={{ gap: 2 }}>
                <span className="row" style={{ gap: 6 }}><ScopeTag scope={sm.memory.scope} /><span className="mono muted">{sm.score.toFixed(3)}</span></span>
                <span style={{ fontSize: "var(--text-subhead)" }}>{truncate(sm.memory.content, 140)}</span>
              </div>
            ))
          ) : (
            <span className="muted" style={{ fontSize: "var(--text-subhead)" }}>Nothing recalled yet.</span>
          )}
        </div>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ activity */

function ActivityStage() {
  const sessions = useResource(() => api.sessions.list(), []);
  const list = sessions.data?.sessions ?? [];
  const [selected, setSelected] = useState("");
  useEffect(() => {
    if (!selected && list.length) setSelected(list[0].session_id);
  }, [list, selected]);
  const events = useResource(() => (selected ? api.sessions.events(selected) : Promise.resolve({ events: [] })), [selected]);

  if (sessions.loading && !list.length) return <div className="surface"><Spinner label="Loading activity" /></div>;
  if (!list.length) {
    return <div className="surface"><EmptyState icon="activity" title="No activity yet" copy="Chat with the assistant or import a transcript; every turn lands here." /></div>;
  }
  return (
    <div className="session-split">
      <div className="surface session-list" role="listbox" aria-label="Sessions">
        {list.map((s) => (
          <button key={s.session_id} className={cn("session-row", s.session_id === selected && "is-active")} role="option"
            aria-selected={s.session_id === selected} onClick={() => setSelected(s.session_id)}>
            <span className="row-between" style={{ gap: 8 }}>
              <span className="mono truncate" style={{ fontSize: "var(--text-caption-1)" }}>{s.session_id}</span>
              <Tag tone={s.pending_events ? "warning" : "success"}>{s.pending_events ? `${s.pending_events} new` : "consolidated"}</Tag>
            </span>
            <span className="session-title">{truncate(s.preview || "(no user turns)", 96)}</span>
            <span className="session-meta"><Icon name="messages" size={12} />{s.events} turns<span>·</span>{timeAgo(s.last_ts * 1000)}</span>
          </button>
        ))}
      </div>
      <div className="surface session-detail">
        <div className="surface-head"><div><h3 className="mono">{selected}</h3><p>Observations recorded for this session (newest last).</p></div></div>
        <div className="session-body">
          {events.loading ? <Spinner label="Loading turns" /> : (events.data?.events ?? []).map((e) => (
            <div key={e.id} className={cn("turn")}>
              <span className="turn-role">{e.payload.role ?? "user"}</span>
              <span className="turn-text" style={{ whiteSpace: "pre-wrap" }}>{String(e.payload.text ?? "")}</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ consolidate */

function ExtractStage({ onReview, onDone }: { onReview: () => void; onDone: () => void }) {
  const { me } = useWorkspace();
  const { toast } = useToast();
  const sessions = useResource(() => api.sessions.list(), []);
  const list = sessions.data?.sessions ?? [];
  const [picked, setPicked] = useState<string[]>([]);
  const [target, setTarget] = useState<string>("user:");
  const [minConfidence, setMinConfidence] = useState(0.6);
  const [result, setResult] = useState<ConsolidationResult | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!picked.length && list.length) setPicked(list.filter((s) => s.pending_events > 0).map((s) => s.session_id).slice(0, 5));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [list.length]);

  const run = async () => {
    if (!picked.length) {
      toast("error", "Choose at least one session");
      return;
    }
    const [scope, scopeId] = target.split(":") as [ScopeLevel, string];
    setBusy(true);
    try {
      const data = await api.sessions.consolidate(picked, { scope, scope_id: scopeId || null }, minConfidence);
      setResult(data);
      onDone();
      toast("success", "Consolidation finished", `${data.proposals.length} proposals · ${data.rejected.length} rejected · ${data.stats.events} new turns`);
      void sessions.refresh();
    } catch (cause) {
      toast("error", "Consolidation failed", errorMessage(cause));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="grid grid-rail">
      <div className="stack">
        <div className="surface">
          <div className="surface-head">
            <div>
              <h3>Sessions to consolidate</h3>
              <p>Only turns added since the last run are read, so re-running is safe and never duplicates proposals.</p>
            </div>
          </div>
          <div className="surface-body stack" style={{ gap: 6 }}>
            {sessions.loading && !list.length ? <Spinner /> : list.length === 0 ? (
              <span className="muted">No sessions yet.</span>
            ) : list.map((s) => (
              <label key={s.session_id} className="switch-row">
                <input type="checkbox" checked={picked.includes(s.session_id)}
                  onChange={(event) => setPicked((prev) => event.target.checked ? [...prev, s.session_id] : prev.filter((x) => x !== s.session_id))} />
                <span className="mono" style={{ fontSize: "var(--text-caption-1)" }}>{s.session_id}</span>
                <span className="muted" style={{ marginLeft: "auto", fontSize: "var(--text-caption-1)" }}>
                  {s.pending_events} new / {s.events} turns
                </span>
              </label>
            ))}
          </div>
        </div>

        {result ? (
          <div className="surface">
            <div className="surface-head">
              <div>
                <h3>{result.proposals.length} proposals</h3>
                <p>Model {result.model_id ?? "none"} · {result.stats.events} turns read · grounded against your own words only.</p>
              </div>
              <Button variant="primary" icon="checklist" onClick={onReview} disabled={!result.proposals.length}>Review</Button>
            </div>
            <div className="surface-body stack">
              {result.proposals.map((m) => <MemoryCard key={m.id} memory={m} />)}
              {result.rejected.length ? (
                <details>
                  <summary className="muted" style={{ cursor: "pointer" }}>{result.rejected.length} candidates rejected</summary>
                  <div className="stack" style={{ marginTop: 8 }}>
                    {result.rejected.map((r, i) => (
                      <div key={i} className="row-between" style={{ gap: 10 }}>
                        <span style={{ fontSize: "var(--text-subhead)" }}>{truncate(r.content ?? r.key ?? "(unparsed output)", 120)}</span>
                        <Tag tone="danger">{r.reason}</Tag>
                      </div>
                    ))}
                  </div>
                </details>
              ) : null}
            </div>
          </div>
        ) : null}
      </div>

      <div className="surface surface-pad stack">
        <strong>Target scope</strong>
        <Select value={target} onChange={(event) => setTarget(event.target.value)}>
          <option value="user:">My memory (user)</option>
          <option value="org:">Organisation ({me?.tenant})</option>
          {(me?.teams ?? []).map((t) => <option key={t.id} value={`team:${t.id}`}>Team · {t.name}</option>)}
        </Select>
        <Field label={`Minimum confidence: ${minConfidence.toFixed(2)}`}>
          <input className="range" type="range" min={0} max={1} step={0.05} value={minConfidence}
            onChange={(event) => setMinConfidence(Number(event.target.value))} />
        </Field>
        <Banner tone="info">Every proposal must quote your own words as evidence. Nothing is recallable until it is approved.</Banner>
        <Button variant="primary" icon="sparkles" onClick={run} loading={busy}>Consolidate {picked.length || ""}</Button>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ recall */

function RecallStage() {
  const { sessionId } = useWorkspace();
  const { toast } = useToast();
  const [query, setQuery] = useState("");
  const [includeSession, setIncludeSession] = useState(true);
  const [result, setResult] = useState<RecallResponse | null>(null);
  const [busy, setBusy] = useState(false);

  const run = async (q = query) => {
    if (!q.trim()) return;
    setBusy(true);
    try {
      setResult(await api.recall({ query: q, k: 8, session_id: includeSession ? sessionId : null }));
    } catch (cause) {
      toast("error", "Recall failed", errorMessage(cause));
    } finally {
      setBusy(false);
    }
  };

  const vote = async (id: string, helpful: boolean) => {
    try {
      await api.memories.feedback([id], helpful);
      toast("success", helpful ? "Marked helpful" : "Marked unhelpful", "Feedback re-weights future recall.");
    } catch (cause) {
      toast("error", "Feedback failed", errorMessage(cause));
    }
  };

  const stages = result?.trace.stages_ms ?? {};
  return (
    <div className="grid grid-rail">
      <div className="stack">
        <div className="surface surface-pad stack">
          <div className="row" style={{ gap: 8 }}>
            <Input value={query} placeholder="Ask what Everstate remembers…" onChange={(event) => setQuery(event.target.value)}
              onKeyDown={(event) => { if (event.key === "Enter") void run(); }} />
            <Button variant="primary" icon="search" onClick={() => run()} loading={busy}>Recall</Button>
          </div>
          <div className="prompt-chips" style={{ padding: 0 }}>
            {["What is my favorite language?", "What should agents never do?", "Which tools do I prefer?"].map((p) => (
              <button key={p} className="prompt-chip" onClick={() => { setQuery(p); void run(p); }}>{p}</button>
            ))}
          </div>
        </div>
        {result ? (
          result.memories.length ? (
            result.memories.map((sm) => (
              <MemoryCard key={sm.memory.id} memory={sm.memory}
                extra={
                  <div className="row-between" style={{ gap: 8, flexWrap: "wrap" }}>
                    <span className="muted mono" style={{ fontSize: "var(--text-caption-1)" }}>
                      score {sm.score.toFixed(3)} = sim {sm.components.similarity?.toFixed(3)} · recency {sm.components.recency?.toFixed(2)} · conf {sm.components.confidence?.toFixed(2)} · utility {sm.components.utility?.toFixed(2)}
                    </span>
                    <span className="row" style={{ gap: 4 }}>
                      <Button size="sm" variant="ghost" icon="tick" onClick={() => vote(sm.memory.id, true)}>Helpful</Button>
                      <Button size="sm" variant="ghost" icon="cancel" onClick={() => vote(sm.memory.id, false)}>Not helpful</Button>
                    </span>
                  </div>
                } />
            ))
          ) : (
            <div className="surface"><EmptyState icon="search" title="Nothing relevant in memory" copy="Approved memories in your scopes appear here." /></div>
          )
        ) : null}
        {result?.suppressed.length ? (
          <div className="surface surface-pad stack">
            <strong>Suppressed by scope arbitration</strong>
            {result.suppressed.map((s) => (
              <span key={s.memory_id} className="muted" style={{ fontSize: "var(--text-subhead)" }}>{s.key}: {s.reason}</span>
            ))}
          </div>
        ) : null}
      </div>
      <div className="stack">
        <div className="surface surface-pad stack">
          <label className="switch-row">
            <input type="checkbox" checked={includeSession} onChange={(event) => setIncludeSession(event.target.checked)} />
            <span>Include working memory of session <span className="mono">{sessionId}</span></span>
          </label>
        </div>
        {result ? (
          <div className="surface surface-pad stack">
            <div className="row-between"><strong>Trace</strong><Tag tone={result.cache_hit ? "success" : "info"}>{result.cache_hit ? "cache hit" : "computed"}</Tag></div>
            <div className="row-between"><span className="muted">Total</span><span className="mono">{result.latency_ms.toFixed(1)} ms</span></div>
            {Object.entries(stages).map(([stage, ms]) => (
              <div key={stage} className="row-between"><span className="muted">{stage}</span><span className="mono">{Number(ms).toFixed(2)} ms</span></div>
            ))}
            {result.cache_hit ? (
              <div className="row-between"><span className="muted">Re-validated against the store</span><span className="mono">{result.trace.validated ?? 0} memories</span></div>
            ) : (
              <div className="row-between"><span className="muted">Candidates → hydrated</span><span className="mono">{result.trace.candidates ?? 0} → {result.trace.hydrated ?? 0}</span></div>
            )}
            {result.context ? <pre className="code-block" style={{ whiteSpace: "pre-wrap" }}>{result.context}</pre> : null}
          </div>
        ) : null}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ page */

export function ChatPage() {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const stage = (STAGES.some((s) => s.value === params.get("stage")) ? params.get("stage") : "capture") as Stage;
  const setStage = (next: Stage) => {
    const nextParams = new URLSearchParams(params);
    nextParams.set("stage", next);
    setParams(nextParams, { replace: true });
  };

  const sessions = useResource(() => api.sessions.list(), []);
  const memories = useResource(() => api.memories.list({ status: "active", limit: 2000 }), []);
  const proposals = useResource(() => api.proposals.list(), [stage]);
  const counts = useMemo(() => ({
    sessions: sessions.data?.sessions.length ?? 0,
    pending: (sessions.data?.sessions ?? []).reduce((n, s) => n + s.pending_events, 0),
    memories: memories.data?.memories.length ?? 0,
    proposals: proposals.data?.proposals.length ?? 0,
  }), [sessions.data, memories.data, proposals.data]);

  return (
    <main className="app-content" id="main-content">
      <PageHeader
        eyebrow={<><Icon name="sparkles" size={13} /> Governed memory</>}
        title="Capture, consolidate, review, recall."
        lede="Talk to the assistant, distill sessions into grounded proposals, approve what is true, then recall it with a full explanation."
        actions={
          <>
            <Button icon="activity" onClick={() => setStage("activity")}>Activity</Button>
            <Button variant="primary" icon="sparkles" onClick={() => setStage("extract")}>Consolidate</Button>
          </>
        }
      />

      <div className="hero-strip" style={{ marginBottom: 18 }}>
        <div>
          <h2>Memory that is <em>earned</em>, not assumed.</h2>
          <p>
            Capture is cheap. Consolidation only proposes, quoting your own words. Nothing reaches an agent until a person
            approves it, and deleting a memory deletes its sources too.
          </p>
        </div>
        <div className="hero-metrics">
          <div className="hero-metric"><b>{formatNumber(counts.sessions)}</b><span>Sessions ({counts.pending} new turns)</span></div>
          <div className="hero-metric"><b>{formatNumber(counts.memories)}</b><span>Active memories</span></div>
          <div className="hero-metric"><b>{formatNumber(counts.proposals)}</b><span>Awaiting review</span></div>
        </div>
      </div>

      <div className="row-between" style={{ marginBottom: 14, gap: 12, flexWrap: "wrap" }}>
        <Segmented
          ariaLabel="Memory lifecycle stage"
          value={stage}
          onChange={setStage}
          options={STAGES.map((s) => ({ value: s.value, label: s.label, icon: s.icon, count: s.value === "review" ? counts.proposals : undefined }))}
        />
        <span className="muted" style={{ fontSize: "var(--text-caption-1)" }}>{STAGES.find((s) => s.value === stage)?.copy}</span>
      </div>

      <div className="stage" key={stage}>
        {stage === "capture" ? <CaptureStage onCaptured={() => void sessions.refresh()} /> : null}
        {stage === "activity" ? <ActivityStage /> : null}
        {stage === "extract" ? <ExtractStage onReview={() => setStage("review")} onDone={() => { void proposals.refresh(); void sessions.refresh(); }} /> : null}
        {stage === "review" ? <ReviewQueue onChange={() => { void proposals.refresh(); void memories.refresh(); }} /> : null}
        {stage === "recall" ? <RecallStage /> : null}
      </div>

      <div className="row" style={{ justifyContent: "flex-end", marginTop: 22 }}>
        <Button variant="ghost" iconRight="arrowRight" onClick={() => navigate("/studio")}>Open memory studio</Button>
      </div>
    </main>
  );
}
