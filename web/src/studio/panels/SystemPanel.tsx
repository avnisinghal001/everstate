import { useState } from "react";
import { api, ApiError } from "../../lib/api";
import { useResource } from "../../lib/hooks";
import { useToast, useWorkspace } from "../../app/Providers";
import { Banner, Button, CodeBlock, Spinner, Tag } from "../../components/ui";
import { DetailRow, ErrorNote, JsonView, type PanelProps } from "../shared";

const message = (cause: unknown) => (cause instanceof ApiError || cause instanceof Error ? cause.message : String(cause));

/** What this deployment actually runs on: adapters, health, pipelines, model ids and recall weights. */
export function SystemPanel(_: PanelProps) {
  const { me } = useWorkspace();
  const { toast } = useToast();
  const health = useResource(() => api.health(), []);
  const describe = useResource(() => api.describe(), []);
  const [busy, setBusy] = useState(false);
  const d = describe.data;
  const ephemeral = Object.keys(d?.ephemeral ?? {});

  const reindex = async () => {
    setBusy(true);
    try {
      const res = await api.admin.reindex();
      toast("success", `Re-indexed ${res.indexed} memories`);
    } catch (cause) {
      toast("error", "Re-index failed", message(cause));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="grid grid-2" style={{ alignItems: "start" }}>
      <div className="stack">
        <ErrorNote error={describe.error ?? health.error} />
        {ephemeral.length ? (
          <Banner tone="warning">
            Running with non-durable or stand-in adapters ({ephemeral.join(", ")}). Data is lost on restart and model output is rule-based.
            Use EVERSTATE_PROFILE=redis or gcp for anything real.
          </Banner>
        ) : null}
        <div className="surface surface-pad">
          <div className="row-between" style={{ marginBottom: 8 }}>
            <strong>Adapters</strong>
            {health.data ? <Tag tone={health.data.ok ? "success" : "danger"}>{health.data.ok ? "healthy" : "degraded"}</Tag> : <Spinner />}
          </div>
          {d ? Object.entries(d.adapters).map(([port, name]) => (
            <DetailRow key={port} label={port}>
              <span className="mono">{name}</span>
              {d.ephemeral[port] ? <Tag tone="warning">ephemeral</Tag> : null}
            </DetailRow>
          )) : <Spinner />}
          {d ? <>
            <DetailRow label="embedding"><span className="mono">{d.embedding.model} · {d.embedding.dimensions}d</span></DetailRow>
            <DetailRow label="llm"><span className="mono">{d.llm}</span></DetailRow>
          </> : null}
        </div>
        <div className="surface surface-pad stack">
          <strong>Pipelines</strong>
          {(d?.pipelines ?? []).map((p) => <span key={p} className="mono" style={{ fontSize: "var(--text-caption-1)" }}>{p}</span>)}
          <strong style={{ marginTop: 8 }}>Recall scoring</strong>
          <span className="mono" style={{ fontSize: "var(--text-caption-1)" }}>
            score = {d?.recall_weights.w_similarity}·similarity + {d?.recall_weights.w_recency}·recency + {d?.recall_weights.w_confidence}·confidence + {d?.recall_weights.w_utility}·(utility − ½)
          </span>
          {me?.is_admin ? <Button size="sm" icon="refresh" onClick={reindex} loading={busy}>Rebuild vector index</Button> : null}
        </div>
      </div>
      <div className="stack">
        <div className="surface surface-pad stack">
          <strong>Consolidation prompt</strong>
          <pre className="code-block" style={{ whiteSpace: "pre-wrap" }}>{d?.consolidation_prompt ?? "…"}</pre>
        </div>
        <details className="surface surface-pad">
          <summary style={{ cursor: "pointer" }}>Raw health report</summary>
          <JsonView value={health.data} />
        </details>
      </div>
    </div>
  );
}
