import { useState } from "react";
import { api, ApiError } from "../../lib/api";
import { useResource } from "../../lib/hooks";
import { useToast, useWorkspace } from "../../app/Providers";
import { Button, Field, Input, Spinner, Tag } from "../../components/ui";
import { EmptyPanel, ErrorNote, type PanelProps } from "../shared";

const message = (cause: unknown) => (cause instanceof ApiError || cause instanceof Error ? cause.message : String(cause));

/** Teams (members + admins) and agents (owner): the facts that decide who may read and write shared scopes. */
export function DirectoryPanel({ onChange }: PanelProps) {
  const { me, email, refreshMe } = useWorkspace();
  const { toast } = useToast();
  const teams = useResource(() => api.teams.list(), []);
  const agents = useResource(() => api.agents.list(), []);
  const [teamDraft, setTeamDraft] = useState({ id: "", name: "" });
  const [agentDraft, setAgentDraft] = useState({ id: "", name: "", description: "" });
  const [memberDraft, setMemberDraft] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<string | null>(null);

  const run = async (key: string, fn: () => Promise<unknown>, success: string) => {
    setBusy(key);
    try {
      await fn();
      toast("success", success);
      await Promise.all([teams.refresh(), agents.refresh(), refreshMe()]);
      onChange?.();
    } catch (cause) {
      toast("error", "Request failed", message(cause));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="grid grid-2" style={{ alignItems: "start" }}>
      <div className="stack">
        <div className="surface surface-pad stack">
          <strong>Teams</strong>
          <p className="muted" style={{ fontSize: "var(--text-subhead)" }}>
            Members read team memory and propose to it; team admins approve. Members must belong to {me?.tenant ?? "your organisation"}.
          </p>
          <div className="form-grid">
            <Field label="Team id"><Input value={teamDraft.id} placeholder="payments" onChange={(e) => setTeamDraft({ ...teamDraft, id: e.target.value })} /></Field>
            <Field label="Name"><Input value={teamDraft.name} placeholder="Payments" onChange={(e) => setTeamDraft({ ...teamDraft, name: e.target.value })} /></Field>
          </div>
          <Button variant="primary" icon="add" loading={busy === "team"} disabled={!teamDraft.id.trim()}
            onClick={() => run("team", () => api.teams.create(teamDraft.id.trim(), teamDraft.name.trim()), "Team created").then(() => setTeamDraft({ id: "", name: "" }))}>
            Create team
          </Button>
        </div>
        <ErrorNote error={teams.error} />
        {teams.loading && !teams.data ? <Spinner /> : (teams.data?.teams ?? []).length === 0 ? (
          <EmptyPanel icon="users" title="No teams yet" copy="Create one to share reviewed memory with colleagues." />
        ) : (teams.data?.teams ?? []).map((t) => {
          const canManage = t.admins.includes(email) || Boolean(me?.is_admin);
          return (
            <div className="surface surface-pad stack" key={t.id}>
              <div className="row-between">
                <div className="row" style={{ gap: 6 }}><strong>{t.name}</strong><span className="mono muted">team:{t.id}</span></div>
                {canManage ? <Button size="sm" variant="ghost" icon="delete" loading={busy === `del-${t.id}`}
                  onClick={() => run(`del-${t.id}`, () => api.teams.remove(t.id), "Team deleted")} aria-label="Delete team" /> : null}
              </div>
              <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                {t.members.map((m) => (
                  <Tag key={m} tone={t.admins.includes(m) ? "accent" : "neutral"}>
                    {m}{t.admins.includes(m) ? " · admin" : ""}
                    {canManage && m !== email ? (
                      <button className="btn btn-ghost btn-sm btn-icon" style={{ marginLeft: 4, minHeight: 0, padding: 0 }} aria-label={`Remove ${m}`}
                        onClick={() => run(`rm-${t.id}-${m}`, () => api.teams.update(t.id, { remove_members: [m], remove_admins: [m] }), "Member removed")}>×</button>
                    ) : null}
                  </Tag>
                ))}
              </div>
              {canManage ? (
                <div className="row" style={{ gap: 6 }}>
                  <Input value={memberDraft[t.id] ?? ""} placeholder="colleague@company.com" onChange={(e) => setMemberDraft({ ...memberDraft, [t.id]: e.target.value })} />
                  <Button size="sm" loading={busy === `add-${t.id}`} disabled={!memberDraft[t.id]?.trim()}
                    onClick={() => run(`add-${t.id}`, () => api.teams.update(t.id, { add_members: [memberDraft[t.id].trim()] }), "Member added").then(() => setMemberDraft({ ...memberDraft, [t.id]: "" }))}>Add</Button>
                  <Button size="sm" variant="ghost" disabled={!memberDraft[t.id]?.trim()}
                    onClick={() => run(`adm-${t.id}`, () => api.teams.update(t.id, { add_admins: [memberDraft[t.id].trim()] }), "Admin added").then(() => setMemberDraft({ ...memberDraft, [t.id]: "" }))}>Add as admin</Button>
                </div>
              ) : null}
            </div>
          );
        })}
      </div>

      <div className="stack">
        <div className="surface surface-pad stack">
          <strong>Agents</strong>
          <p className="muted" style={{ fontSize: "var(--text-subhead)" }}>
            An agent scope holds instructions for one agent. Its owner (or a tenant admin) reads and approves its memory.
          </p>
          <div className="form-grid">
            <Field label="Agent id"><Input value={agentDraft.id} placeholder="code-reviewer" onChange={(e) => setAgentDraft({ ...agentDraft, id: e.target.value })} /></Field>
            <Field label="Name"><Input value={agentDraft.name} placeholder="Code reviewer" onChange={(e) => setAgentDraft({ ...agentDraft, name: e.target.value })} /></Field>
            <Field label="Description" className="span-2"><Input value={agentDraft.description} onChange={(e) => setAgentDraft({ ...agentDraft, description: e.target.value })} /></Field>
          </div>
          <Button variant="primary" icon="add" loading={busy === "agent"} disabled={!agentDraft.id.trim()}
            onClick={() => run("agent", () => api.agents.create(agentDraft.id.trim(), agentDraft.name.trim(), agentDraft.description.trim()), "Agent registered")
              .then(() => setAgentDraft({ id: "", name: "", description: "" }))}>
            Register agent
          </Button>
        </div>
        <ErrorNote error={agents.error} />
        {(agents.data?.agents ?? []).map((a) => (
          <div className="surface surface-pad row-between" key={a.id}>
            <div className="stack" style={{ gap: 2 }}>
              <span className="row" style={{ gap: 6 }}><strong>{a.name}</strong><span className="mono muted">agent:{a.id}</span></span>
              <span className="muted" style={{ fontSize: "var(--text-caption-1)" }}>owner {a.owner}{a.description ? ` · ${a.description}` : ""}</span>
            </div>
            {a.owner === email || me?.is_admin ? (
              <Button size="sm" variant="ghost" icon="delete" loading={busy === `adel-${a.id}`}
                onClick={() => run(`adel-${a.id}`, () => api.agents.remove(a.id), "Agent removed")} aria-label="Remove agent" />
            ) : null}
          </div>
        ))}
      </div>
    </div>
  );
}
