import { useMemo, useState } from "react";
import { api, errorMessage } from "../../lib/api";
import { useResource } from "../../lib/hooks";
import { useToast, useWorkspace } from "../../app/Providers";
import { copyText, formatDate, truncate } from "../../lib/utils";
import type { Memory, MemoryKind, ScopeLevel } from "../../lib/types";
import {
  Banner,
  Button,
  ConfirmDialog,
  Drawer,
  Field,
  Input,
  Modal,
  Segmented,
  Select,
  Spinner,
  Tag,
  Textarea,
} from "../../components/ui";
import { DetailRow, EmptyPanel, ErrorNote, MemoryCard, ScopeTag, statusTone, type PanelProps } from "../shared";

const KINDS: MemoryKind[] = ["fact", "preference", "guardrail", "procedure", "episode"];
const STATUSES = ["active", "proposed", "superseded", "rejected", "all"] as const;
type Status = (typeof STATUSES)[number];

interface Draft {
  target: string; // "user:" | "org:" | "team:<id>" | "agent:<id>"
  key: string;
  content: string;
  kind: MemoryKind;
  confidence: number;
}

function MemoryEditor({ open, onClose, initial, onSaved }: { open: boolean; onClose: () => void; initial: Draft; onSaved: () => void }) {
  const { me } = useWorkspace();
  const { toast } = useToast();
  const [draft, setDraft] = useState<Draft>(initial);
  const [busy, setBusy] = useState(false);
  const [lastOpen, setLastOpen] = useState(false);
  if (open !== lastOpen) {
    setLastOpen(open);
    if (open) setDraft(initial);
  }
  const save = async () => {
    const [scope, scopeId] = draft.target.split(":") as [ScopeLevel, string];
    setBusy(true);
    try {
      const res = await api.memories.remember({ scope, scope_id: scopeId || null, key: draft.key.trim(), content: draft.content.trim(),
        kind: draft.kind, confidence: draft.confidence });
      toast("success", res.requires_review ? "Saved as a proposal" : "Memory saved",
        res.requires_review ? "Shared scopes need a reviewer before agents can use it." : res.memory.version > 1 ? `Version ${res.memory.version} supersedes the previous one.` : undefined);
      onSaved();
      onClose();
    } catch (cause) {
      toast("error", "Save failed", errorMessage(cause));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal open={open} onClose={onClose} title="Write a memory"
      description="Writing an existing key creates a new version and keeps the old one for audit."
      footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button>
        <Button variant="primary" onClick={save} loading={busy} disabled={!draft.key.trim() || !draft.content.trim()}>Save</Button></>}>
      <div className="form-grid">
        <Field label="Scope">
          <Select value={draft.target} onChange={(event) => setDraft({ ...draft, target: event.target.value })}>
            <option value="user:">My memory (active immediately)</option>
            <option value="org:">Organisation {me?.tenant} (needs review)</option>
            {(me?.teams ?? []).map((t) => <option key={t.id} value={`team:${t.id}`}>Team · {t.name} (needs review)</option>)}
            {(me?.agents ?? []).map((a) => <option key={a.id} value={`agent:${a.id}`}>Agent · {a.name} (needs review)</option>)}
          </Select>
        </Field>
        <Field label="Kind">
          <Select value={draft.kind} onChange={(event) => setDraft({ ...draft, kind: event.target.value as MemoryKind })}>
            {KINDS.map((k) => <option key={k} value={k}>{k}</option>)}
          </Select>
        </Field>
        <Field label="Key" className="span-2" hint="A canonical slot such as favorite_language. Arbitration groups memories by key.">
          <Input value={draft.key} onChange={(event) => setDraft({ ...draft, key: event.target.value })} />
        </Field>
        <Field label="Content" className="span-2">
          <Textarea rows={4} value={draft.content} onChange={(event) => setDraft({ ...draft, content: event.target.value })} />
        </Field>
        <Field label={`Confidence ${draft.confidence.toFixed(2)}`} className="span-2">
          <input className="range" type="range" min={0} max={1} step={0.05} value={draft.confidence}
            onChange={(event) => setDraft({ ...draft, confidence: Number(event.target.value) })} />
        </Field>
      </div>
    </Modal>
  );
}

function MemoryDetail({ memory, onClose, onChanged, onEdit }: { memory: Memory | null; onClose: () => void; onChanged: () => void; onEdit: (m: Memory) => void }) {
  const { toast } = useToast();
  const history = useResource(() => (memory ? api.memories.history(memory.id) : Promise.resolve({ versions: [] })), [memory?.id]);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  if (!memory) return null;

  const forget = async () => {
    setBusy(true);
    try {
      const receipt = await api.memories.forget([memory.id]);
      const planes = Object.entries(receipt.planes).map(([k, v]) => `${k} ${v}`).join(" · ");
      if (receipt.incomplete.length) {
        toast("error", `Deleted ${receipt.deleted.length} version(s); cleanup incomplete`,
          `Could not confirm: ${receipt.incomplete.join(", ")}. The memory is gone from storage; cached copies expire on their own. ${planes}`);
      } else {
        toast("success", `Deleted ${receipt.deleted.length} version(s)`, planes);
      }
      setConfirm(false);
      onChanged();
      onClose();
    } catch (cause) {
      toast("error", "Delete failed", errorMessage(cause));
    } finally {
      setBusy(false);
    }
  };
  const vote = async (helpful: boolean) => {
    try {
      await api.memories.feedback([memory.id], helpful);
      toast("success", "Feedback recorded");
      onChanged();
    } catch (cause) {
      toast("error", "Feedback failed", errorMessage(cause));
    }
  };

  return (
    <Drawer open={Boolean(memory)} onClose={onClose} title={memory.key} description={memory.content}
      footer={
        <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
          <Button size="sm" icon="tick" onClick={() => vote(true)}>Helpful</Button>
          <Button size="sm" icon="cancel" onClick={() => vote(false)}>Not helpful</Button>
          <Button size="sm" icon="pencil" onClick={() => onEdit(memory)}>New version</Button>
          <Button size="sm" variant="danger" icon="delete" onClick={() => setConfirm(true)}>Delete</Button>
        </div>
      }>
      <div className="stack">
        <div>
          <DetailRow label="Scope"><ScopeTag scope={memory.scope} /></DetailRow>
          <DetailRow label="Status"><Tag tone={statusTone(memory.status)}>{memory.status}</Tag></DetailRow>
          <DetailRow label="Kind">{memory.kind}</DetailRow>
          <DetailRow label="Version">{memory.version}</DetailRow>
          <DetailRow label="Confidence">{memory.confidence.toFixed(2)}</DetailRow>
          <DetailRow label="Source">{memory.provenance.source} by {memory.provenance.actor}</DetailRow>
          {memory.provenance.model_id ? <DetailRow label="Model">{memory.provenance.model_id}</DetailRow> : null}
          {memory.provenance.event_ids.length ? <DetailRow label="Source events">{memory.provenance.event_ids.length}</DetailRow> : null}
          {memory.metadata.evidence ? <DetailRow label="Evidence">“{String(memory.metadata.evidence)}”</DetailRow> : null}
          <DetailRow label="Updated">{formatDate(memory.updated_at * 1000)}</DetailRow>
          {memory.expires_at ? <DetailRow label="Expires">{formatDate(memory.expires_at * 1000)}</DetailRow> : null}
          <DetailRow label="Id"><span className="mono">{memory.id}</span></DetailRow>
        </div>
        <strong>Version history</strong>
        {history.loading ? <Spinner /> : (history.data?.versions ?? []).map((v) => (
          <div key={v.id} className="row-between" style={{ gap: 10, alignItems: "flex-start" }}>
            <span style={{ fontSize: "var(--text-subhead)" }}>v{v.version} · {truncate(v.content, 120)}</span>
            <Tag tone={statusTone(v.status)}>{v.status}</Tag>
          </div>
        ))}
      </div>
      <ConfirmDialog open={confirm} title="Delete this memory everywhere?" destructive busy={busy} confirmLabel="Delete"
        copy="Deletes every version of this memory, the conversation turns it was extracted from, and its cached vectors. An audit record keeps only ids, never content."
        onConfirm={forget} onClose={() => setConfirm(false)} />
    </Drawer>
  );
}

export function MemoriesPanel({ onChange }: PanelProps) {
  const { me } = useWorkspace();
  const { toast } = useToast();
  const [status, setStatus] = useState<Status>("active");
  const [scopeFilter, setScopeFilter] = useState("ALL");
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<Memory | null>(null);
  const [editorOpen, setEditorOpen] = useState(false);
  const [editorDraft, setEditorDraft] = useState<Draft>({ target: "user:", key: "", content: "", kind: "fact", confidence: 1 });
  const [importOpen, setImportOpen] = useState(false);
  const [importText, setImportText] = useState("");
  const resource = useResource(() => api.memories.list({ status, limit: 2000 }), [status]);
  const memories = resource.data?.memories ?? [];

  const filtered = useMemo(() => memories.filter((m) => {
    if (scopeFilter !== "ALL" && !m.scope.startsWith(scopeFilter)) return false;
    const q = query.trim().toLowerCase();
    return !q || m.key.toLowerCase().includes(q) || m.content.toLowerCase().includes(q);
  }), [memories, scopeFilter, query]);

  const grouped = useMemo(() => {
    const groups = new Map<string, Memory[]>();
    for (const m of filtered) groups.set(m.scope, [...(groups.get(m.scope) ?? []), m]);
    const order = ["user", "session", "agent", "team", "org"];
    return [...groups.entries()].sort((a, b) => order.indexOf(a[0].split(":")[0]) - order.indexOf(b[0].split(":")[0]));
  }, [filtered]);

  const refresh = async () => {
    await resource.refresh();
    onChange?.();
  };

  const openEditor = (base?: Memory) => {
    const [level, ...rest] = (base?.scope ?? "user:").split(":");
    const target = level === "user" || level === "org" ? `${level}:` : `${level}:${rest.join(":")}`;
    setEditorDraft({ target, key: base?.key ?? "", content: base?.content ?? "", kind: base?.kind ?? "fact", confidence: base?.confidence ?? 1 });
    setSelected(null);
    setEditorOpen(true);
  };

  const exportAll = async () => {
    try {
      const pack = await api.memories.export();
      const blob = new Blob([JSON.stringify(pack, null, 2)], { type: "application/json" });
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = `everstate-memories-${new Date().toISOString().slice(0, 10)}.json`;
      link.click();
      URL.revokeObjectURL(link.href);
    } catch (cause) {
      toast("error", "Export failed", errorMessage(cause));
    }
  };

  const importAll = async () => {
    try {
      const parsed = JSON.parse(importText) as { memories?: Array<Record<string, unknown>> } | Array<Record<string, unknown>>;
      const items = Array.isArray(parsed) ? parsed : parsed.memories ?? [];
      const res = await api.memories.import(items);
      toast(res.errors.length ? "error" : "success", `Imported ${res.active} active, ${res.proposed} proposed`,
        res.errors.length ? `${res.errors.length} skipped: ${res.errors[0].error}` : undefined);
      setImportOpen(false);
      setImportText("");
      await refresh();
    } catch (cause) {
      toast("error", "Import failed", errorMessage(cause));
    }
  };

  return (
    <div className="stack">
      <ErrorNote error={resource.error} />
      <div className="row-between" style={{ gap: 10, flexWrap: "wrap" }}>
        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          <Input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search memory…" style={{ width: 230 }} />
          <Select value={scopeFilter} onChange={(event) => setScopeFilter(event.target.value)} style={{ width: 170 }}>
            <option value="ALL">All my scopes</option>
            <option value="user:">Personal</option>
            <option value="org:">Organisation</option>
            <option value="team:">Teams</option>
            <option value="agent:">Agents</option>
          </Select>
          <Segmented ariaLabel="Status" value={status} onChange={setStatus}
            options={STATUSES.map((s) => ({ value: s, label: s }))} />
        </div>
        <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
          <Button icon="fileImport" onClick={() => setImportOpen(true)}>Import</Button>
          <Button icon="fileExport" onClick={exportAll}>Export</Button>
          <Button variant="primary" icon="add" onClick={() => openEditor()}>New memory</Button>
        </div>
      </div>

      {resource.loading && !resource.data ? (
        <div className="surface"><Spinner label="Loading memories" /></div>
      ) : filtered.length === 0 ? (
        <EmptyPanel icon="brain" title={memories.length ? "No memories match" : "No memories here yet"}
          copy={memories.length ? "Try another scope, status or search." : "Chat, consolidate a session and approve the proposals, or write one by hand."}
          action={<Button variant="primary" icon="add" onClick={() => openEditor()}>New memory</Button>} />
      ) : (
        grouped.map(([scope, items]) => (
          <details className="surface" key={scope} open>
            <summary style={{ display: "flex", alignItems: "center", gap: 9, padding: "13px 15px", cursor: "pointer", listStyle: "none" }}>
              <ScopeTag scope={scope} />
              <span className="muted" style={{ fontSize: "var(--text-caption-1)" }}>{items.length} {items.length === 1 ? "memory" : "memories"}</span>
            </summary>
            <div className="surface-body stack">
              {items.map((m) => <MemoryCard key={m.id} memory={m} onOpen={() => setSelected(m)} />)}
            </div>
          </details>
        ))
      )}

      {me?.personal_tenant ? (
        <Banner tone="info">You are in a personal tenant. Organisation memory is shared only with people whose email domain is configured as an organisation (EVERSTATE_ORG_DOMAINS).</Banner>
      ) : null}

      <MemoryDetail memory={selected} onClose={() => setSelected(null)} onChanged={() => void refresh()} onEdit={openEditor} />
      <MemoryEditor open={editorOpen} onClose={() => setEditorOpen(false)} initial={editorDraft} onSaved={() => void refresh()} />
      <Modal open={importOpen} onClose={() => setImportOpen(false)} title="Import memories" wide
        description="Paste an export file. Personal memories become active; shared-scope memories become proposals."
        footer={<><Button variant="ghost" onClick={() => setImportOpen(false)}>Cancel</Button>
          <Button variant="primary" onClick={importAll} disabled={!importText.trim()}>Import</Button></>}>
        <Textarea rows={14} value={importText} onChange={(event) => setImportText(event.target.value)}
          placeholder='{"memories": [{"scope": "user", "key": "editor", "content": "I use Zed.", "kind": "preference"}]}' />
        <Button size="sm" variant="ghost" icon="copy" onClick={() => copyText('{"memories": [{"scope": "user", "key": "editor", "content": "I use Zed.", "kind": "preference"}]}')}>Copy example</Button>
      </Modal>
    </div>
  );
}
