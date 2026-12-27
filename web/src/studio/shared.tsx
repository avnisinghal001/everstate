import type { ReactNode } from "react";
import type { Memory } from "../lib/types";
import { prettyJson, timeAgo } from "../lib/utils";
import { Icon } from "../components/Icon";
import { Banner, Button, Tag } from "../components/ui";

export interface PanelProps {
  onChange?: () => void;
}

const SCOPE_TONE: Record<string, "accent" | "info" | "warning" | "success" | "neutral"> = {
  org: "warning",
  team: "info",
  agent: "accent",
  user: "success",
  session: "neutral",
};

export function ScopeTag({ scope }: { scope: string }) {
  const [level, ...rest] = scope.split(":");
  const id = rest.join(":");
  const label = level === "user" ? "you" : level === "session" ? id.split("/").slice(1).join("/") || id : id;
  return <Tag tone={SCOPE_TONE[level] ?? "neutral"}>{level}{label ? ` · ${label}` : ""}</Tag>;
}

export function statusTone(status: string): "success" | "warning" | "danger" | "neutral" {
  return status === "active" ? "success" : status === "proposed" ? "warning" : status === "rejected" ? "danger" : "neutral";
}

export function MemoryCard({ memory, extra, actions, onOpen }: { memory: Memory; extra?: ReactNode; actions?: ReactNode; onOpen?: () => void }) {
  const utility = memory.metadata.utility;
  return (
    <div className="memory-card">
      <div className="row-between" style={{ alignItems: "flex-start", gap: 10 }}>
        <div style={{ minWidth: 0 }}>
          <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
            <span className="memory-key">{memory.key}</span>
            <ScopeTag scope={memory.scope} />
            <Tag>{memory.kind}</Tag>
            <Tag tone={statusTone(memory.status)}>{memory.status}</Tag>
            {memory.version > 1 ? <Tag>v{memory.version}</Tag> : null}
          </div>
          <div className="memory-meta" style={{ marginTop: 5 }}>
            <span>{memory.provenance.source}</span>
            <span>·</span>
            <span>{timeAgo(memory.updated_at * 1000)}</span>
            <span>·</span>
            <span>confidence {memory.confidence.toFixed(2)}</span>
            {utility ? <><span>·</span><span>👍 {utility.helpful ?? 0} 👎 {utility.unhelpful ?? 0}</span></> : null}
          </div>
        </div>
        <div className="row" style={{ gap: 6, flex: "none" }}>
          {actions}
          {onOpen ? <Button size="sm" variant="ghost" icon="chevronRight" onClick={onOpen} aria-label="Open memory" /> : null}
        </div>
      </div>
      <p className="memory-value">{memory.content}</p>
      {memory.metadata.evidence ? (
        <p className="muted" style={{ fontSize: "var(--text-caption-1)" }}>Evidence: “{String(memory.metadata.evidence)}”</p>
      ) : null}
      {extra}
    </div>
  );
}

export function EmptyPanel({
  icon = "sparkles",
  title,
  copy,
  action,
}: {
  icon?: Parameters<typeof Icon>[0]["name"];
  title: string;
  copy?: string;
  action?: ReactNode;
}) {
  return (
    <div className="surface">
      <div className="empty" style={{ padding: "44px 24px" }}>
        <span className="empty-icon">
          <Icon name={icon} size={20} />
        </span>
        <strong>{title}</strong>
        {copy ? <p>{copy}</p> : null}
        {action}
      </div>
    </div>
  );
}

export function DetailRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="row-between" style={{ alignItems: "flex-start", gap: 14, padding: "7px 0", borderBottom: "1px solid var(--border)" }}>
      <span className="muted" style={{ fontSize: "var(--text-caption-1)", minWidth: 92 }}>{label}</span>
      <span style={{ fontSize: "var(--text-subhead)", textAlign: "right", overflowWrap: "anywhere" }}>{children}</span>
    </div>
  );
}

export function JsonView({ value }: { value: unknown }) {
  return <pre className="code-block" style={{ maxHeight: 340 }}>{prettyJson(value)}</pre>;
}

export function ErrorNote({ error }: { error?: string | null }) {
  if (!error) return null;
  return (
    <Banner tone="error">
      <Icon name="alert" size={16} />
      <span style={{ flex: 1 }}>{error}</span>
    </Banner>
  );
}
