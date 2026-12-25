import { useState } from "react";
import { api, ApiError } from "../../lib/api";
import { useResource } from "../../lib/hooks";
import { useToast } from "../../app/Providers";
import { Banner, Button, Input, Spinner, Tag } from "../../components/ui";
import { EmptyPanel, ErrorNote, MemoryCard, type PanelProps } from "../shared";

const message = (cause: unknown) => (cause instanceof ApiError || cause instanceof Error ? cause.message : String(cause));

/** Pending proposals: approve makes them recallable (superseding older versions); reject closes them. */
export function ReviewQueue({ onChange }: PanelProps) {
  const { toast } = useToast();
  const resource = useResource(() => api.proposals.list(), []);
  const [busy, setBusy] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const proposals = resource.data?.proposals ?? [];
  const reviewable = proposals.filter((p) => p.can_review);

  const act = async (ids: string[], approve: boolean, key = `${approve ? "a" : "r"}-${ids[0]}`) => {
    setBusy(key);
    try {
      if (approve) {
        const res = await api.proposals.promote(ids);
        toast("success", `${res.promoted.length} approved`, res.skipped.length ? `${res.skipped.length} were already handled by someone else.` : undefined);
      } else {
        const res = await api.proposals.reject(ids, reason);
        toast("success", `${res.rejected} rejected`);
      }
      await resource.refresh();
      onChange?.();
    } catch (cause) {
      toast("error", approve ? "Approve failed" : "Reject failed", message(cause));
      await resource.refresh();
    } finally {
      setBusy(null);
    }
  };

  if (resource.loading && !resource.data) return <div className="surface"><Spinner label="Loading proposals" /></div>;
  return (
    <div className="stack">
      <ErrorNote error={resource.error} />
      {proposals.length === 0 ? (
        <EmptyPanel icon="checklist" title="Nothing to review" copy="Consolidate a session, or write to a shared scope, to create proposals." />
      ) : (
        <>
          <div className="row-between" style={{ gap: 10, flexWrap: "wrap" }}>
            <span className="muted">{proposals.length} pending · {reviewable.length} you can review</span>
            <div className="row" style={{ gap: 6 }}>
              <Input value={reason} onChange={(event) => setReason(event.target.value)} placeholder="Reason for rejecting (optional)" style={{ width: 240 }} />
              <Button disabled={!reviewable.length} loading={busy === "all-r"}
                onClick={() => act(reviewable.map((p) => p.id), false, "all-r")}>Reject all</Button>
              <Button variant="primary" icon="checkCircle" disabled={!reviewable.length} loading={busy === "all-a"}
                onClick={() => act(reviewable.map((p) => p.id), true, "all-a")}>Approve all</Button>
            </div>
          </div>
          {reviewable.length < proposals.length ? (
            <Banner tone="info">Proposals in shared scopes (org, team, agent) are reviewed by their admins or owners; you can see them but not approve them.</Banner>
          ) : null}
          {proposals.map((p) => (
            <MemoryCard key={p.id} memory={p} actions={
              p.can_review ? (
                <>
                  <Button size="sm" variant="primary" icon="checkCircle" loading={busy === `a-${p.id}`} onClick={() => act([p.id], true)}>Approve</Button>
                  <Button size="sm" variant="ghost" loading={busy === `r-${p.id}`} onClick={() => act([p.id], false)}>Reject</Button>
                </>
              ) : <Tag>awaiting reviewer</Tag>
            } />
          ))}
        </>
      )}
    </div>
  );
}

export function ReviewPanel(props: PanelProps) {
  return <ReviewQueue {...props} />;
}
