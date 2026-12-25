import { useEffect, useState } from "react";
import { api, ApiError } from "../../lib/api";
import { useResource } from "../../lib/hooks";
import { useToast, useWorkspace } from "../../app/Providers";
import { cn, formatDate, timeAgo, truncate } from "../../lib/utils";
import { Icon } from "../../components/Icon";
import { Button, ConfirmDialog, Input, Spinner, Tag } from "../../components/ui";
import { EmptyPanel, ErrorNote, MemoryCard, type PanelProps } from "../shared";
import type { ConsolidationResult } from "../../lib/types";

const message = (cause: unknown) => (cause instanceof ApiError || cause instanceof Error ? cause.message : String(cause));

export function SessionsPanel({ onChange }: PanelProps) {
  const { toast } = useToast();
  const { setSessionId } = useWorkspace();
  const resource = useResource(() => api.sessions.list(), []);
  const sessions = resource.data?.sessions ?? [];
  const [query, setQuery] = useState("");
  const [selectedId, setSelectedId] = useState("");
  const [result, setResult] = useState<ConsolidationResult | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [confirm, setConfirm] = useState(false);

  const visible = sessions.filter((s) => !query || s.session_id.includes(query) || s.preview.toLowerCase().includes(query.toLowerCase()));
  useEffect(() => {
    if (!selectedId && visible.length) setSelectedId(visible[0].session_id);
  }, [visible, selectedId]);
  const selected = sessions.find((s) => s.session_id === selectedId);
  const events = useResource(() => (selectedId ? api.sessions.events(selectedId) : Promise.resolve({ events: [] })), [selectedId]);

  const consolidate = async () => {
    if (!selected) return;
    setBusy("consolidate");
    try {
      const res = await api.sessions.consolidate([selected.session_id], { scope: "user" });
      setResult(res);
      toast("success", `${res.proposals.length} proposals`, `${res.rejected.length} rejected · ${res.stats.events} new turns read`);
      await resource.refresh();
      onChange?.();
    } catch (cause) {
      toast("error", "Consolidation failed", message(cause));
    } finally {
      setBusy(null);
    }
  };

  const remove = async () => {
    if (!selected) return;
    setBusy("delete");
    try {
      const res = await api.sessions.remove(selected.session_id);
      toast("success", "Session deleted", `${res.events} turns and ${res.memories} working memories removed`);
      setConfirm(false);
      setSelectedId("");
      setResult(null);
      await resource.refresh();
    } catch (cause) {
      toast("error", "Delete failed", message(cause));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="stack">
      <div className="row-between" style={{ gap: 10, flexWrap: "wrap" }}>
        <Input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search sessions…" style={{ width: 240 }} />
        <Button icon="refresh" onClick={() => void resource.refresh()} loading={resource.loading}>Refresh</Button>
      </div>
      <ErrorNote error={resource.error} />
      {resource.loading && !sessions.length ? (
        <div className="surface"><Spinner label="Loading sessions" /></div>
      ) : !sessions.length ? (
        <EmptyPanel icon="messages" title="No sessions captured" copy="Chat with the assistant or import a transcript; sessions appear here." />
      ) : (
        <div className="session-split">
          <div className="surface session-list" role="listbox" aria-label="Sessions">
            {visible.map((s) => (
              <button key={s.session_id} className={cn("session-row", s.session_id === selectedId && "is-active")} role="option"
                aria-selected={s.session_id === selectedId} onClick={() => { setSelectedId(s.session_id); setResult(null); }}>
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
            {selected ? (
              <>
                <div className="surface-head">
                  <div style={{ minWidth: 0 }}>
                    <h3 className="mono truncate">{selected.session_id}</h3>
                    <p>{selected.events} turns · started {formatDate(selected.first_ts * 1000)}
                      {selected.consolidated_at ? ` · consolidated ${timeAgo(selected.consolidated_at * 1000)}` : " · never consolidated"}</p>
                  </div>
                  <div className="row" style={{ gap: 6 }}>
                    <Button size="sm" icon="message" onClick={() => { setSessionId(selected.session_id); window.location.assign("/"); }}>Continue</Button>
                    <Button size="sm" variant="primary" icon="sparkles" onClick={consolidate} loading={busy === "consolidate"}>Consolidate</Button>
                    <Button size="sm" variant="danger" icon="delete" onClick={() => setConfirm(true)} aria-label="Delete session" />
                  </div>
                </div>
                <div className="session-body">
                  {result ? (
                    <div className="stack" style={{ marginBottom: 12 }}>
                      {result.proposals.map((p) => <MemoryCard key={p.id} memory={p} />)}
                      {result.rejected.map((r, i) => (
                        <div key={i} className="row-between"><span className="muted">{truncate(r.content ?? r.key ?? "", 100)}</span><Tag tone="danger">{r.reason}</Tag></div>
                      ))}
                    </div>
                  ) : null}
                  {events.loading ? <Spinner label="Loading turns" /> : (events.data?.events ?? []).map((e) => (
                    <div key={e.id} className="turn">
                      <span className="turn-role">{e.payload.role ?? "user"}</span>
                      <span className="turn-text" style={{ whiteSpace: "pre-wrap" }}>{String(e.payload.text ?? "")}</span>
                    </div>
                  ))}
                </div>
              </>
            ) : null}
          </div>
        </div>
      )}
      <ConfirmDialog open={confirm} title="Delete this session?" destructive busy={busy === "delete"} confirmLabel="Delete session"
        copy="Removes every recorded turn and the session's working memory. Approved memories stay; delete them individually to remove them."
        onConfirm={remove} onClose={() => setConfirm(false)} />
    </div>
  );
}
