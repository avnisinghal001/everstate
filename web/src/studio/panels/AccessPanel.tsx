import { useState } from "react";
import { api, ApiError } from "../../lib/api";
import { useResource } from "../../lib/hooks";
import { useToast } from "../../app/Providers";
import { copyText, formatDate } from "../../lib/utils";
import { Banner, Button, CodeBlock, Field, Input, Spinner } from "../../components/ui";
import { EmptyPanel, ErrorNote, type PanelProps } from "../shared";

const message = (cause: unknown) => (cause instanceof ApiError || cause instanceof Error ? cause.message : String(cause));

/** Personal API keys for agents (MCP, SDK, scripts). A key acts as you, with your permissions. */
export function AccessPanel(_: PanelProps) {
  const { toast } = useToast();
  const keys = useResource(() => api.apiKeys.list(), []);
  const [name, setName] = useState("");
  const [secret, setSecret] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const origin = window.location.origin;

  const create = async () => {
    setBusy("create");
    try {
      const res = await api.apiKeys.create(name.trim());
      setSecret(res.secret);
      setName("");
      await keys.refresh();
    } catch (cause) {
      toast("error", "Could not create a key", message(cause));
    } finally {
      setBusy(null);
    }
  };

  const revoke = async (id: string) => {
    setBusy(id);
    try {
      await api.apiKeys.revoke(id);
      toast("success", "Key revoked");
      await keys.refresh();
    } catch (cause) {
      toast("error", "Revoke failed", message(cause));
    } finally {
      setBusy(null);
    }
  };

  const mcpConfig = JSON.stringify({
    mcpServers: {
      everstate: {
        command: "python",
        args: ["-m", "everstate.mcp"],
        env: { EVERSTATE_URL: origin, EVERSTATE_API_KEY: secret ?? "es_…" },
      },
    },
  }, null, 2);

  return (
    <div className="grid grid-2" style={{ alignItems: "start" }}>
      <div className="stack">
        <div className="surface surface-pad stack">
          <strong>API keys</strong>
          <p className="muted" style={{ fontSize: "var(--text-subhead)" }}>
            Keys authenticate agents as you. Memories an agent writes are proposals you approve; keys cannot create other keys.
          </p>
          <div className="row" style={{ gap: 6 }}>
            <Field label="Key name" className="span-2"><Input value={name} placeholder="laptop-claude-code" onChange={(e) => setName(e.target.value)} /></Field>
          </div>
          <Button variant="primary" icon="key" onClick={create} loading={busy === "create"} disabled={!name.trim()}>Create key</Button>
          {secret ? (
            <Banner tone="warning">
              <div className="stack" style={{ gap: 6, width: "100%" }}>
                <strong>Copy this key now: it is shown only once.</strong>
                <span className="mono" style={{ overflowWrap: "anywhere" }}>{secret}</span>
                <Button size="sm" icon="copy" onClick={async () => { await copyText(secret); toast("success", "Key copied"); }}>Copy</Button>
              </div>
            </Banner>
          ) : null}
        </div>
        <ErrorNote error={keys.error} />
        {keys.loading && !keys.data ? <Spinner /> : (keys.data?.keys ?? []).length === 0 ? (
          <EmptyPanel icon="key" title="No API keys" copy="Create one to connect an MCP client or script." />
        ) : (keys.data?.keys ?? []).map((k) => (
          <div className="surface surface-pad row-between" key={k.id}>
            <div className="stack" style={{ gap: 2 }}>
              <strong>{k.name}</strong>
              <span className="mono muted" style={{ fontSize: "var(--text-caption-1)" }}>{k.prefix}… · created {formatDate(k.created_at * 1000)}</span>
            </div>
            <Button size="sm" variant="danger" loading={busy === k.id} onClick={() => revoke(k.id)}>Revoke</Button>
          </div>
        ))}
      </div>
      <div className="stack">
        <div className="surface surface-pad stack">
          <strong>Connect an MCP client</strong>
          <p className="muted" style={{ fontSize: "var(--text-subhead)" }}>
            Install with <span className="mono">pip install "everstate[mcp]"</span>, then add this server to your client configuration.
            Tools: recall, remember (proposes), observe, end_session, list_proposals. There is no approve tool.
          </p>
          <CodeBlock>{mcpConfig}</CodeBlock>
          <Button size="sm" icon="copy" onClick={async () => { await copyText(mcpConfig); toast("success", "Configuration copied"); }}>Copy configuration</Button>
        </div>
        <div className="surface surface-pad stack">
          <strong>Call the REST API</strong>
          <CodeBlock>{`curl -s ${origin}/api/v2/recall \\
  -H "Authorization: Bearer ${secret ?? "es_…"}" \\
  -H "Content-Type: application/json" \\
  -d '{"query": "What is my favorite language?"}'`}</CodeBlock>
        </div>
      </div>
    </div>
  );
}
