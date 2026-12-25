import { Icon } from "../components/Icon";
import { Button, Tag } from "../components/ui";

const FLOW = [
  { icon: "message" as const, title: "Capture", copy: "Chat turns, imported transcripts and agent activity are appended to the event log, per user and session." },
  { icon: "sparkles" as const, title: "Consolidate", copy: "An LLM proposes memories from your new turns only. Each one must quote your own words, or it is rejected." },
  { icon: "checklist" as const, title: "Review", copy: "Proposals are quarantined. A person approves them; shared scopes need their admin or owner." },
  { icon: "database" as const, title: "Store", copy: "Approval writes a new version atomically. The old version is superseded, never overwritten." },
  { icon: "search" as const, title: "Recall", copy: "Vector search over your scopes, re-checked against the store, scored, arbitrated and explained." },
];

const SCOPES = [
  ["ORG", "Rules for the whole organisation. Anyone proposes; tenant admins approve."],
  ["TEAM", "Conventions of one team. Members read and propose; team admins approve."],
  ["AGENT", "Instructions for one agent. Its owner reads and approves."],
  ["USER", "Your own facts and preferences. Only you can read them; your writes are active at once."],
  ["SESSION", "Working memory for one conversation. Expires on its own."],
];

export function HowItWorksPage() {
  return (
    <main className="app-content reading" id="main-content" style={{ maxWidth: 900 }}>
      <header className="doc-hero">
        <div className="page-eyebrow"><Icon name="brain" size={13} /> Architecture</div>
        <h1>Memory you can trust an agent with.</h1>
        <p>
          Everstate is one memory engine behind every client: this console, the REST API, MCP coding agents and ADK agents.
          Every request is tied to a verified identity, checked by one authorization policy, and runs through the same pipelines.
        </p>
        <div className="row" style={{ marginTop: 16, gap: 8, flexWrap: "wrap" }}>
          <Button variant="primary" icon="message" onClick={() => window.location.assign("/")}>Try the loop</Button>
          <Button icon="server" onClick={() => window.location.assign("/studio?s=system")}>See what this deployment runs</Button>
        </div>
      </header>

      <section className="doc-section" id="lifecycle">
        <h2>The lifecycle</h2>
        <p>Nothing becomes recallable just because a model said it. Each stage is visible in the console.</p>
        <div className="flow">
          {FLOW.map((step, index) => (
            <div key={step.title} style={{ display: "contents" }}>
              <div className="flow-node">
                <b><Icon name={step.icon} size={14} /> {step.title}</b>
                <span>{step.copy}</span>
              </div>
              {index < FLOW.length - 1 ? <div className="flow-arrow"><Icon name="arrowRight" size={16} /></div> : null}
            </div>
          ))}
        </div>
      </section>

      <section className="doc-section" id="scopes">
        <h2>Scopes and who may do what</h2>
        <p>
          Your tenant comes from your verified email: a configured organisation domain, or a personal tenant otherwise. You never type
          a user id; the server derives it from your sign-in.
        </p>
        <div className="kpi-grid">
          {SCOPES.map(([name, copy]) => <div key={name} className="kpi"><b>{name}</b><span>{copy}</span></div>)}
        </div>
        <p>
          When two memories share a key, arbitration picks one: guardrails let the broadest scope win (an org rule beats a personal one);
          everything else lets the narrowest win (your preference beats the team default). The loser is shown as suppressed, with the reason.
        </p>
      </section>

      <section className="doc-section" id="recall">
        <h2>How recall ranks</h2>
        <p>
          <span className="mono">score = 0.75·similarity + 0.15·recency + 0.10·confidence + 0.20·(utility − ½)</span>. Utility is the
          Beta-posterior mean of your helpful / not-helpful feedback, so it starts neutral and moves only with evidence. The trace shows
          the time spent in each stage and how many candidates the store rejected.
        </p>
      </section>

      <section className="doc-section" id="guarantees">
        <h2>Guarantees, and how they are tested</h2>
        <ul>
          <li><b>One active version.</b> Concurrent writes of the same key leave exactly one active memory; tested against the in-memory, Redis and Spanner (emulator) stores.</li>
          <li><b>No cross-user leakage.</b> Session ids are namespaced per user and consolidation reads only your own turns.</li>
          <li><b>Delete means delete.</b> Forgetting a memory removes its older versions, the turns it was extracted from and its cached vectors; the audit log keeps ids only.</li>
          <li><b>Safe retries.</b> Re-running consolidation reads only new turns, so it never duplicates proposals.</li>
          <li><b>Fails safe.</b> A stale vector index can hide a memory but never show a deleted, superseded or foreign one.</li>
        </ul>
      </section>

      <section className="doc-section" id="stack">
        <h2>Deployment profiles</h2>
        <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
          <Tag>local: in-process, offline models</Tag>
          <Tag>redis: Redis 8 for everything</Tag>
          <Tag>gcp: Spanner + Vertex AI, Redis as cache</Tag>
        </div>
        <div className="doc-callout">
          The local profile loses data on restart and uses rule-based stand-ins for the language model. The service refuses to start
          on Cloud Run with it unless explicitly allowed for a throwaway demo.
        </div>
      </section>
    </main>
  );
}
