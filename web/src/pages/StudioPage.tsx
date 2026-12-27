import { useMemo } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import { useResource } from "../lib/hooks";
import { useWorkspace } from "../app/Providers";
import { formatNumber } from "../lib/utils";
import { Icon, type IconName } from "../components/Icon";
import { Button, PageHeader, Tag } from "../components/ui";
import { MemoriesPanel } from "../studio/panels/MemoriesPanel";
import { ReviewPanel } from "../studio/panels/ReviewPanel";
import { SessionsPanel } from "../studio/panels/SessionsPanel";
import { DirectoryPanel } from "../studio/panels/DirectoryPanel";
import { AccessPanel } from "../studio/panels/AccessPanel";
import { SystemPanel } from "../studio/panels/SystemPanel";

export type StudioSection = "memories" | "review" | "sessions" | "directory" | "access" | "system";

const SECTIONS: Array<{ value: StudioSection; label: string; icon: IconName; copy: string }> = [
  { value: "memories", label: "Memories", icon: "brain", copy: "Every memory you can read, grouped by scope, with versions and provenance" },
  { value: "review", label: "Review queue", icon: "checklist", copy: "Proposals waiting for approval before agents can recall them" },
  { value: "sessions", label: "Sessions", icon: "messages", copy: "Recorded conversations: inspect, consolidate or delete" },
  { value: "directory", label: "Teams & agents", icon: "users", copy: "Who can read and approve shared memory" },
  { value: "access", label: "API keys & MCP", icon: "key", copy: "Connect coding agents and scripts as yourself" },
  { value: "system", label: "System", icon: "server", copy: "Adapters, health, pipelines and models this deployment runs" },
];

export function StudioPage() {
  const [params] = useSearchParams();
  const raw = params.get("s");
  const section: StudioSection = SECTIONS.some((s) => s.value === raw) ? (raw as StudioSection) : "memories";
  const { me } = useWorkspace();
  const memories = useResource(() => api.memories.list({ status: "active", limit: 2000 }), [section]);
  const proposals = useResource(() => api.proposals.list(), [section]);
  const sessions = useResource(() => api.sessions.list(), [section]);
  const refreshCounts = () => {
    void memories.refresh();
    void proposals.refresh();
    void sessions.refresh();
  };

  const counts = useMemo(() => ({
    memories: memories.data?.memories.length ?? 0,
    proposals: proposals.data?.proposals.length ?? 0,
    reviewable: (proposals.data?.proposals ?? []).filter((p) => p.can_review).length,
    sessions: sessions.data?.sessions.length ?? 0,
  }), [memories.data, proposals.data, sessions.data]);
  const meta = SECTIONS.find((s) => s.value === section)!;

  return (
    <main className="app-content wide" id="main-content">
      <PageHeader
        eyebrow={<><Icon name="brain" size={13} /> Memory studio</>}
        title="The memory bank, in the open."
        lede="Every memory is scoped, sourced, versioned and deletable. Review what consolidation proposed and audit what agents can recall."
        actions={<Button icon="refresh" onClick={refreshCounts}>Refresh</Button>}
      />

      <div className="grid grid-4" style={{ marginBottom: 18 }}>
        <StatCard icon="brain" label="Active memories" value={formatNumber(counts.memories)} meta="in scopes you can read" />
        <StatCard icon="checklist" label="Proposals" value={formatNumber(counts.proposals)} meta={`${counts.reviewable} you can review`} />
        <StatCard icon="messages" label="Sessions" value={formatNumber(counts.sessions)} meta="recorded conversations" />
        <StatCard icon="users" label="Teams" value={formatNumber(me?.teams.length ?? 0)} meta={me ? `${me.tenant}${me.is_admin ? " · admin" : ""}` : ""} />
      </div>

      <div className="studio-panel">
        <div className="row-between" style={{ gap: 12, flexWrap: "wrap" }}>
          <div>
            <h2 className="section-title">{meta.label}</h2>
            <p className="section-copy">{meta.copy}</p>
          </div>
          {section === "review" ? (
            <Tag tone={counts.reviewable ? "warning" : "success"} dot>{counts.reviewable ? `${counts.reviewable} to review` : "queue clear"}</Tag>
          ) : <Tag tone="accent"><Icon name={meta.icon} size={12} /> {section}</Tag>}
        </div>
        {section === "memories" ? <MemoriesPanel onChange={refreshCounts} /> : null}
        {section === "review" ? <ReviewPanel onChange={refreshCounts} /> : null}
        {section === "sessions" ? <SessionsPanel onChange={refreshCounts} /> : null}
        {section === "directory" ? <DirectoryPanel onChange={refreshCounts} /> : null}
        {section === "access" ? <AccessPanel /> : null}
        {section === "system" ? <SystemPanel /> : null}
      </div>
    </main>
  );
}

function StatCard({ icon, label, value, meta }: { icon: IconName; label: string; value: string; meta: string }) {
  return (
    <div className="stat stat-accent">
      <span className="stat-label"><Icon name={icon} size={14} />{label}</span>
      <span className="stat-value">{value}</span>
      <span className="stat-meta">{meta}</span>
    </div>
  );
}
