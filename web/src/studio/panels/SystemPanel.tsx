import { useState } from "react";
import { api, errorMessage } from "../../lib/api";
import { useResource } from "../../lib/hooks";
import { useToast, useWorkspace } from "../../app/Providers";
import { Banner, Button, Spinner, Tag } from "../../components/ui";
import { DetailRow, ErrorNote, JsonView, type PanelProps } from "../shared";


/** What this deployment actually runs on: adapters, health, pipelines, model ids and recall weights. */
export function SystemPanel(_: PanelProps) {
  const { me } = useWorkspace();
  const { toast } = useToast();
  const health = useResource(() => api.health(), []);
  const describe = useResource(() => api.describe(), []);
  const [busy, setBusy] = useState(false);
  const d = describe.data;
  const nonDurable = Object.keys(d?.non_durable ?? {});
  const standIns = d?.stand_ins ?? {};
  const store = health.data?.store as { persistence?: { durable?: boolean | null } } | undefined;
  const redisNotPersisted = d?.adapters.store === "redis" && store?.persistence?.durable === false;

  const reindex = async () => {
    setBusy(true);
    try {
      const res = await api.admin.reindex();
      toast("success", `Re-indexed ${res.indexed} memories`);
    } catch (cause) {
      toast("error", "Re-index failed", errorMessage(cause));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="grid grid-2" style={{ alignItems: "start" }}>
      <div className="stack">
        <ErrorNote error={describe.error ?? health.error} />
        {nonDurable.length ? (
          <Banner tone="warning">
            {nonDurable.join(", ")} {nonDurable.length === 1 ? "is" : "are"} kept in process memory and lost when the server restarts.
            Use EVERSTATE_PROFILE=redis or gcp to keep memories.
          </Banner>
        ) : null}
        {redisNotPersisted ? (
          <Banner tone="warning">
            <span>
              Redis persistence is off (no AOF, no RDB snapshots), so memories are lost if Redis restarts.
              Enable <span className="mono">appendonly yes</span> or a <span className="mono">save</span> schedule to keep them.
            </span>
          </Banner>
        ) : null}
        {standIns.llm ? (
          <Banner tone="info">
            Chat and consolidation use the rule-based offline stand-in (EVERSTATE_LLM=offline), not a language model.
            Stored memories are not affected. Set EVERSTATE_LLM to a real model for natural replies and proposals.
          </Banner>
        ) : null}
        {standIns.embedder ? (
          <Banner tone="info">
            Recall uses the hashing stand-in embedder, which matches shared words rather than meaning. Set EVERSTATE_EMBEDDER for semantic recall.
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
              {d.non_durable[port] ? <Tag tone="warning">in memory</Tag>
                : d.stand_ins[port] ? <Tag tone="info">stand-in</Tag>
                : d.ephemeral[port] ? <Tag>per process</Tag> : null}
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
          {d ? (
            <span className="muted" style={{ fontSize: "var(--text-caption-1)" }}>
              Memories with similarity below <span className="mono">{d.recall_weights.min_similarity}</span> are not recalled
              ({d.recall_weights.min_similarity_source} for {d.embedding.model}).
            </span>
          ) : null}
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
