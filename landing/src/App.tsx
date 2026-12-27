import { useEffect, useState, type ReactNode } from "react";
import { Brain, type RegionKey } from "./art/Brain";
import { HeroScene } from "./art/HeroScene";
import { InfraScene } from "./art/InfraScene";
import { NatureBackdrop } from "./art/Nature";
import { Pictogram, type PictogramName } from "./art/Pictogram";

const REPO = "https://github.com/avnisinghal001/everstate";
const CLONE = "git clone https://github.com/avnisinghal001/everstate.git";
const RUN = `cd everstate
make install   # uv + npm dependencies
make build     # the dashboard bundle
make api       # http://localhost:8080`;

function useReveal() {
  useEffect(() => {
    const io = new IntersectionObserver(
      (es) => es.forEach((e) => e.isIntersecting && (e.target.classList.add("in"), io.unobserve(e.target))),
      { rootMargin: "0px 0px -6% 0px", threshold: 0.1 },
    );
    document.querySelectorAll(".reveal").forEach((el) => io.observe(el));
    const nav = document.querySelector(".nav");
    const onScroll = () => nav?.classList.toggle("scrolled", window.scrollY > 8);
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => { io.disconnect(); window.removeEventListener("scroll", onScroll); };
  }, []);
}

function Mark() {
  return (
    <svg width="26" height="26" viewBox="0 0 26 26" aria-hidden="true">
      <path d="M13 2 23.4 8v10L13 24 2.6 18V8Z" fill="var(--fg)" />
      <path d="M13 2 23.4 8 13 14 2.6 8Z" fill="var(--clay)" />
      <path d="M13 14v10" stroke="var(--bg)" strokeWidth="1" opacity=".5" />
    </svg>
  );
}

/* ------------------------------------------------------------------ code helpers */
const TOKENS = /(#[^\n]*)|("(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*')|\b(from|import|async|await|def|return|with|as|for|in|const)\b/g;

/** Minimal highlighting for the copy-paste snippets: comments, strings and keywords. */
function highlight(code: string): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0, n = 0;
  for (const m of code.matchAll(TOKENS)) {
    const at = m.index ?? 0;
    if (at > last) out.push(code.slice(last, at));
    out.push(<span className={m[1] ? "c" : m[2] ? "s" : "k"} key={n++}>{m[0]}</span>);
    last = at + m[0].length;
  }
  if (last < code.length) out.push(code.slice(last));
  return out;
}

function CopyButton({ text, label = "copy" }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button className="copy-btn" type="button" aria-label={`Copy: ${text.split("\n")[0]}`}
      onClick={() => { navigator.clipboard?.writeText(text); setCopied(true); setTimeout(() => setCopied(false), 1400); }}>
      {copied ? "copied" : label}
    </button>
  );
}

function Terminal({ title, code, plain, wrap }: { title: string; code: string; plain?: boolean; wrap?: boolean }) {
  return (
    <div className={`term${wrap ? " term-wrap" : ""}`}>
      <div className="term-bar"><i /><i /><i /><span>{title}</span><CopyButton text={code} /></div>
      <pre><code>{plain ? code : highlight(code)}</code></pre>
    </div>
  );
}

/* ------------------------------------------------------------------ hero: how an agent reaches Everstate */
const ICON = {
  agent: "M12 3v3M7 7h10a3 3 0 0 1 3 3v6a3 3 0 0 1-3 3H7a3 3 0 0 1-3-3v-6a3 3 0 0 1 3-3ZM9 12.5v.5M15 12.5v.5M9.5 16h5",
  mcp: "M9 7V4M15 7V4M7 7h10v4a5 5 0 0 1-10 0V7ZM12 16v4",
  py: "M8 4h5a3 3 0 0 1 3 3v3H9a3 3 0 0 0-3 3v1H5a2 2 0 0 1-2-2V9a5 5 0 0 1 5-5ZM16 20h-5a3 3 0 0 1-3-3v-3h7a3 3 0 0 0 3-3v-1h1a2 2 0 0 1 2 2v3a5 5 0 0 1-5 5Z",
  api: "M8 8l-4 4 4 4M16 8l4 4-4 4M13.5 5l-3 14",
  db: "M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3ZM4 6v6c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6",
};

function Icon({ d, size = 18 }: { d: string; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={d} /></svg>
  );
}

function Wire({ fan }: { fan?: "in" | "out" }) {
  const paths = fan === "out" ? ["M50 0 C50 55 16.7 45 16.7 100", "M50 0 L50 100", "M50 0 C50 55 83.3 45 83.3 100"]
    : fan === "in" ? ["M16.7 0 C16.7 55 50 45 50 100", "M50 0 L50 100", "M83.3 0 C83.3 55 50 45 50 100"]
    : ["M50 0 L50 100"];
  return (
    <svg className={`hs-wire ${fan ? "hs-wire-fan" : ""}`} viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
      {paths.map((d) => <path className="base" d={d} vectorEffect="non-scaling-stroke" key={d} />)}
      {paths.map((d, i) => <path className="flow" d={d} vectorEffect="non-scaling-stroke" style={{ animationDelay: `${-i * 0.45}s` }} key={`${d}f`} />)}
    </svg>
  );
}

function HeroStack() {
  return (
    <figure className="hstack" aria-label="Agents reach Everstate through MCP, the Python service or the REST API; the engine runs on pluggable backends">
      <div className="hs-grid" aria-hidden="true" />
      <div className="hs-layer hs-agent">
        <span className="hs-ic"><Icon d={ICON.agent} size={20} /></span>
        <div><b>Your AI agent</b><span className="hs-chips"><i>Google ADK</i><i>LangGraph</i><i>Plain Python</i><i>Any MCP client</i></span></div>
      </div>
      <Wire fan="out" />
      <div className="hs-row">
        <div className="hs-tile"><span className="hs-ic"><Icon d={ICON.mcp} /></span><b>MCP server</b><code>5 governed tools</code></div>
        <div className="hs-tile"><span className="hs-ic"><Icon d={ICON.py} /></span><b>Python</b><code>MemoryService</code></div>
        <div className="hs-tile"><span className="hs-ic"><Icon d={ICON.api} /></span><b>REST API</b><code>/api/v2 · FastAPI</code></div>
      </div>
      <Wire fan="in" />
      <div className="hs-engine">
        <div className="hs-engine-head">
          <svg width="30" height="30" viewBox="0 0 26 26" aria-hidden="true"><path d="M13 2 23.4 8v10L13 24 2.6 18V8Z" fill="#f3f1ea" /><path d="M13 2 23.4 8 13 14 2.6 8Z" fill="var(--clay)" /></svg>
          <div><b>Everstate memory engine</b><span>scoped · versioned · explainable</span></div>
          <span className="hs-live" title="What an agent writes is a proposal until a person approves it"><i />governed</span>
        </div>
        <ol className="hs-verbs"><li>Remember</li><li>Recall</li><li>Consolidate</li><li>Govern</li><li>Forget</li></ol>
      </div>
      <Wire />
      <div className="hs-layer hs-infra">
        <span className="hs-ic"><Icon d={ICON.db} size={20} /></span>
        <div><b>Pluggable backends</b><span className="hs-chips"><i>Redis 8</i><i>Spanner</i><i>Vertex AI</i><i>Qdrant</i><i>Pinecone</i><i>Ollama</i><i>OpenAI-compatible</i></span></div>
      </div>
    </figure>
  );
}

function Head({ kicker, title, children, stack }: { kicker: string; title: ReactNode; children?: ReactNode; stack?: boolean }) {
  return (
    <div className={`sec-head reveal ${stack ? "stack" : ""}`}>
      <div><span className="kicker">{kicker}</span><h2>{title}</h2></div>
      {children && <p>{children}</p>}
    </div>
  );
}

/* ------------------------------------------------------------------ data */
const PRINCIPLES: Array<{ key: RegionKey; icon: PictogramName; title: string; brain: string; body: string }> = [
  { key: "hippocampus", icon: "session", title: "Capture fast, keep briefly", brain: "hippocampus",
    body: "Every session gets short-term working memory under its id. It's cheap to write and expires on its own." },
  { key: "sleep", icon: "dream", title: "Consolidate while idle", brain: "sleep",
    body: "When a session ends, consolidation turns raw activity into proposed memories. Only evidence quoted verbatim survives." },
  { key: "neocortex", icon: "memory", title: "Store what lasts", brain: "neocortex",
    body: "Approved memories are versioned, scoped and searchable by meaning. New versions supersede old ones; nothing is overwritten." },
  { key: "prefrontal", icon: "rules", title: "Let rules govern behaviour", brain: "prefrontal cortex",
    body: "Organisation guardrails outrank team rules and personal preferences, and every override is explained." },
  { key: "plasticity", icon: "feedback", title: "Strengthen what helps", brain: "plasticity",
    body: "“That helped” and “that didn’t” update a per-memory utility, so useful memories rise and noise sinks." },
  { key: "forgetting", icon: "forget", title: "Forget on purpose", brain: "forgetting",
    body: "Working memory decays by TTL. Deletion removes a memory from storage, index and caches, with a receipt." },
];

/* Every snippet below was run against the current code (see docs/PROGRESS.md, "Landing site"). */
const FRAMEWORKS: Array<{ id: string; label: string; note: ReactNode; code: string }> = [
  { id: "adk", label: "Google ADK",
    note: "build_agent binds the agent to one verified person. Its save_memory tool only proposes: nothing an agent writes is recalled until that person approves it.",
    code: `import os
from everstate import Everstate, MemoryService, principal_for
from everstate.integrations.adk import build_agent

es = Everstate.from_env()
ada = MemoryService(es, principal_for("ada@acme.com"))   # the one person this agent acts for

# Tools: recall_memory, and save_memory, which only proposes.
root_agent = build_agent(ada, model=os.environ["EVERSTATE_LLM_MODEL"])` },
  { id: "langgraph", label: "LangGraph",
    note: "memory_tools returns the same two governed tools as plain async functions; wrap them as LangChain tools. Tested with LangChain 1.7 and LangGraph 1.3.",
    code: `from langchain.agents import create_agent   # LangGraph-based agent (LangChain 1.x)
from langchain_core.tools import tool
from everstate import Everstate, MemoryService, principal_for
from everstate.integrations.adk import memory_tools   # plain async functions, any framework

es = Everstate.from_env()
ada = MemoryService(es, principal_for("ada@acme.com"))
tools = [tool(f) for f in memory_tools(ada)]   # recall_memory, save_memory (proposals only)

agent = create_agent("google_genai:<your-model>", tools=tools)   # or any chat model object` },
  { id: "mcp", label: "MCP client",
    note: <>Claude Desktop, Cursor or any MCP client. Run the service, create a personal key on the <b>API keys &amp; MCP</b> page, and the server exposes five tools; memories an agent writes become proposals.</>,
    code: `{
  "mcpServers": {
    "everstate": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/everstate",
               "python", "-m", "everstate.mcp"],
      "env": {
        "EVERSTATE_URL": "http://localhost:8080",
        "EVERSTATE_API_KEY": "es_…"
      }
    }
  }
}` },
  { id: "python", label: "Plain Python",
    note: "No framework. MemoryService authorizes every call for one person; with the default local profile this runs offline, with no cloud account.",
    code: `import asyncio
from everstate import Everstate, MemoryService, principal_for

async def main():
    async with Everstate.from_env() as es:                       # local profile: in memory, offline models
        ada = MemoryService(es, principal_for("ada@acme.com"))   # every call is authorized as Ada
        await ada.observe("My favorite language is Go. Never deploy on Fridays.", session="s-1")
        state = await ada.consolidate(["s-1"])                    # proposals, each quoting the session
        await ada.promote([p.id for p in state.proposals])        # nothing is recalled until approved
        hits = await ada.recall("Can I deploy on Friday?")
        print(hits.context_block())

asyncio.run(main())   # uv run python app.py` },
  { id: "rest", label: "REST / any language",
    note: "Any stack that can send HTTP. Locally, sign in with the developer login; in production, use Google sign-in or a personal API key (Authorization: Bearer es_…).",
    code: `# sign in once (local developer login), then call /api/v2 with the session cookie
curl -c jar -X POST localhost:8080/api/auth/session \\
     -H 'content-type: application/json' \\
     -d '{"idToken":"local-dev-login","email":"ada@acme.com"}'

curl -b jar -X POST localhost:8080/api/v2/memories \\
     -H 'content-type: application/json' \\
     -d '{"key":"diet","content":"Ada is vegetarian.","kind":"preference"}'

curl -b jar -X POST localhost:8080/api/v2/recall \\
     -H 'content-type: application/json' \\
     -d '{"query":"Is Ada vegetarian?","k":3}'` },
];

const DEPLOY: Array<{ name: string; tag: string; body: string; code: string }> = [
  { name: "Docker", tag: "any machine",
    body: "Dashboard and API on Redis 8 and Ollama with EmbeddingGemma, rule-based stand-in LLM. The bundled Redis keeps no data across restarts.",
    code: "make simulator              # Redis 8 + Ollama\ndocker compose up console   # :8080" },
  { name: "Google Cloud Run", tag: "managed",
    body: "Builds the image from source and deploys the service with the gcp profile. It refuses to start on in-memory adapters.",
    code: "export GOOGLE_CLOUD_PROJECT=<your-project>\nexport EVERSTATE_LLM_MODEL=<gemini-model-id>\nexport AUTH_ALLOWED_EMAILS=<you@company.com>\nbash scripts/deploy_cloud_run_source.sh" },
  { name: "Terraform", tag: "infrastructure",
    body: "Spanner, Cloud Run, the service account and IAM for the gcp profile.",
    code: "cd terraform\ncp terraform.tfvars.example terraform.tfvars\nterraform init && terraform apply" },
];

const ROADMAP: Array<{ status: "next" | "planned" | "research"; title: string; body: string }> = [
  { status: "next", title: "Run the Google Cloud path live",
    body: "Spanner (including ANN and contention), Vertex AI embeddings and Gemini, Firebase sign-in and several Cloud Run instances are tested against the Spanner emulator and SDK fakes only. Next is a real project." },
  { status: "next", title: "Re-embed on a model change",
    body: "Recall only serves memories embedded with the active model, so switching models (even to EmbeddingGemma's faster Q8 build) needs a resumable re-embedding job first." },
  { status: "next", title: "Answers that need inference",
    body: "Similarity alone misses about half of indirect questions (a dinner question against a vegetarian preference) without flooding unrelated ones. A reasoning step that reranks borderline matches is the fix we are measuring next." },
  { status: "planned", title: "Calibrate every embedder",
    body: "The relevance floor is calibrated and held-out tested for EmbeddingGemma only; Vertex AI and OpenAI-compatible embedders use a permissive default until measured." },
  { status: "planned", title: "Public benchmarks",
    body: "LongMemEval and MemoryAgentBench, with long-context and no-memory controls, next to today's synthetic suites." },
  { status: "planned", title: "Background consolidation",
    body: "Consolidation runs inside the request today. Long sessions should move to a queue." },
  { status: "research", title: "Per-tenant adapters",
    body: "Small LoRA adapters per tenant, only once memory-level learning has measurably plateaued." },
];

const CODE: Record<string, ReactNode> = {
  Python: (
    <>
      <span className="k">from</span> everstate <span className="k">import</span> Everstate, Scope{"\n"}
      org, ada, me = <span className="s">"acme.com"</span>, <span className="s">"ada@acme.com"</span>, Scope.<span className="f">parse</span>(<span className="s">"user:ada@acme.com"</span>){"\n\n"}
      <span className="c"># the engine API: tenant and actor are explicit (MemoryService adds authorization)</span>{"\n"}
      <span className="k">async with</span> Everstate.<span className="f">from_env</span>() <span className="k">as</span> es:{"\n"}
      {"    "}<span className="c"># awake: capture a session</span>{"\n"}
      {"    "}<span className="k">await</span> es.<span className="f">observe</span>(org, ada, <span className="s">"I don't eat meat. Mornings work best."</span>, session_id=<span className="s">"s-101"</span>){"\n\n"}
      {"    "}<span className="c"># asleep: grounded proposals, then a person promotes them</span>{"\n"}
      {"    "}dream = <span className="k">await</span> es.<span className="f">end_session</span>(org, ada, <span className="s">"s-101"</span>, target=me){"\n"}
      {"    "}<span className="k">await</span> es.<span className="f">promote</span>(org, ada, [p.id <span className="k">for</span> p <span className="k">in</span> dream.proposals]){"\n\n"}
      {"    "}<span className="c"># a week later, a different session</span>{"\n"}
      {"    "}hits = <span className="k">await</span> es.<span className="f">recall</span>(org, <span className="s">"plan a team lunch with Ada"</span>,{"\n"}
      {"                           "}scopes=es.<span className="f">scopes</span>(org=org, user=ada)){"\n"}
      {"    "}prompt = hits.<span className="f">context_block</span>()   <span className="c"># + trace, scores, citations</span>
    </>
  ),
  HTTP: (
    <>
      <span className="c"># tenant and user come from the signed-in identity, never the body</span>{"\n"}
      <span className="k">POST</span> /api/v2/recall{"\n"}
      {"{"} <span className="s">"query"</span>: <span className="s">"plan a team lunch with Ada"</span>, <span className="s">"k"</span>: 5 {"}"}{"\n\n"}
      <span className="c">→ 200</span>{"\n"}
      {"{"} <span className="s">"memories"</span>: [{"{"} <span className="s">"memory"</span>: {"{"} <span className="s">"key"</span>: <span className="s">"diet"</span>, <span className="s">"content"</span>: <span className="s">"Ada is vegetarian."</span>, … {"}"},{"\n"}
      {"                 "}<span className="s">"score"</span>: 0.81, <span className="s">"components"</span>: {"{"} <span className="s">"similarity"</span>: 0.74, … {"}"} {"}"}],{"\n"}
      {"  "}<span className="s">"suppressed"</span>: [{"{"} <span className="s">"key"</span>: <span className="s">"deploy_day"</span>, <span className="s">"reason"</span>: <span className="s">"guardrail@org takes precedence"</span> {"}"}],{"\n"}
      {"  "}<span className="s">"cache_hit"</span>: false, <span className="s">"trace"</span>: {"{"} <span className="s">"stages_ms"</span>: {"{"} <span className="s">"embed_query"</span>: …, <span className="s">"vector_search"</span>: … {"}"} {"}"} {"}"}
    </>
  ),
  Config: (
    <>
      <span className="c"># pick a profile, override any single port</span>{"\n"}
      EVERSTATE_PROFILE=<span className="s">gcp</span>          <span className="c"># Spanner system of record + Vertex AI, Redis as cache</span>{"\n"}
      EVERSTATE_INDEX=<span className="s">qdrant</span>          <span className="c"># or redis · spanner · pinecone · memory</span>{"\n"}
      EVERSTATE_EMBEDDER=<span className="s">vertex</span>       <span className="c"># gemini-embedding-001 · or ollama (EmbeddingGemma)</span>{"\n"}
      EVERSTATE_EMBED_DIMENSIONS=<span className="s">768</span>{"\n"}
      EVERSTATE_LLM_MODEL=<span className="s">&lt;gemini-model-id&gt;</span>  <span className="c"># required for chat and consolidation on gcp</span>{"\n"}
      EVERSTATE_ADMINS=<span className="s">admin@acme.com</span>  <span className="c"># who may promote shared memories</span>
    </>
  ),
};

/* ------------------------------------------------------------------ page */
export default function App() {
  useReveal();
  const [region, setRegion] = useState<RegionKey>("sleep");
  const [tab, setTab] = useState("Python");
  const [fw, setFw] = useState(FRAMEWORKS[0].id);
  const framework = FRAMEWORKS.find((f) => f.id === fw) ?? FRAMEWORKS[0];

  return (
    <>
      <header className="nav">
        <div className="wrap nav-in">
          <a className="brand" href="#top"><Mark /><span className="brand-name">Everstate</span></a>
          <nav className="nav-links" aria-label="Sections">
            <a href="#product">Product</a><a href="#principles">Principles</a><a href="#uses">Use cases</a>
            <a href="#benchmarks">Benchmarks</a><a href="#get-started">Get started</a><a href="#frameworks">Frameworks</a>
            <a href="#roadmap">Roadmap</a>
          </nav>
          <div className="nav-cta">
            <a className="btn btn-line btn-sm" href={REPO}>GitHub</a>
            <a className="btn btn-ink btn-sm" href="#get-started">Clone &amp; run</a>
          </div>
        </div>
      </header>

      <main id="top">
        {/* ---------------------------------------------------------- hero */}
        <section className="hero">
          <div className="wrap hero-top">
            <div>
            <span className="kicker"><b>●</b>&nbsp; Memory infrastructure for AI agents</span>
            <h1>Agents that remember what <em>matters</em>.</h1>
            <p className="lede">
              Everstate turns scattered conversations, transcripts and tool calls into memory your agents can trust:
              <strong> captured per session, consolidated when a session ends, approved by people,</strong> and recalled
              with the source and score of every answer.
            </p>
            <div className="hero-actions">
              <a className="btn btn-clay" href="#get-started">Clone &amp; run</a>
              <a className="btn btn-line" href="#frameworks">Use with your framework</a>
              <span className="install">git clone avnisinghal001/everstate<CopyButton text={CLONE} /></span>
            </div>
            </div>
            <HeroStack />
          </div>
          <div className="wrap proof" aria-label="Measured results">
            <div><b>1</b><span>active version after 40 concurrent writers on 4 engine replicas</span></div>
            <div><b>0</b><span>agent-written memories recalled before a person approves them</span></div>
            <div><b>86%</b><span>of unrelated questions return nothing on a held-out set (EmbeddingGemma)</span></div>
            <div><b>3</b><span>backends every change is tested on: in-process, Redis 8, Spanner emulator</span></div>
          </div>
          <div className="scene-wrap">
            <div className="scene-scroll" ref={(el) => { if (el && el.scrollWidth > el.clientWidth && el.scrollLeft === 0) el.scrollLeft = (el.scrollWidth - el.clientWidth) * 0.42; }}>
              <HeroScene />
            </div>
          </div>
        </section>

        {/* ---------------------------------------------------------- product, nature cards */}
        <section className="sec" id="product">
          <div className="wrap">
            <Head kicker="The product" title="Memory that behaves like memory.">
              Not a pile of embeddings. Memories have versions, owners, scopes and an expiry, and the system can
              tell you why it recalled each one.
            </Head>
            <div className="nature-grid">
              <article className="nature-card reveal">
                <div className="nature">
                  <NatureBackdrop variant="meadow" />
                  <div className="vignette stack-cards">
                    <div className="ui back"><div className="ui-row"><span className="strike">Ada writes services in Go</span><span className="pill">superseded</span></div></div>
                    <div className="ui mid"><div className="ui-row"><span className="strike">Ada works from Porto</span><span className="pill">replaced</span></div></div>
                    <div className="ui">
                      <div className="ui-row"><span className="k">user · ada</span><span className="pill now">current · v3</span></div>
                      <div className="ui-row" style={{ display: "block" }}>
                        <div style={{ fontSize: 15, fontWeight: 500 }}>Ada writes Rust for systems work</div>
                        <div style={{ color: "#6f6d66", marginTop: 4 }}>Learned in session s-117 · approved by Ada</div>
                      </div>
                      <div className="ui-row"><span className="k">provenance · 3 events</span><span className="pill">updated 2d ago</span></div>
                    </div>
                  </div>
                </div>
                <div><h3>Updates, not pile-ups</h3><p><b>Every change is a new version.</b> Old beliefs are kept for audit, never silently overwritten, and only the current one is recalled.</p></div>
              </article>

              <article className="nature-card reveal">
                <div className="nature">
                  <NatureBackdrop variant="coast" />
                  <div className="vignette ui">
                    <div className="ui-row"><span className="k">recall · “can I deploy on Friday?”</span></div>
                    <div className="ui-row"><span>Never deploy to production on Fridays</span><span className="pill win">org · wins</span></div>
                    <div className="ui-row"><span>Use uv to run the test suite</span><span className="pill">team</span></div>
                    <div className="ui-row"><span className="strike">Ada ships on Friday afternoons</span><span className="pill">user · suppressed</span></div>
                    <div className="ui-row" style={{ color: "#6f6d66" }}><span className="k">reason</span><span style={{ marginInlineStart: "auto" }}>guardrail@org takes precedence</span></div>
                  </div>
                </div>
                <div><h3>Rules that scope like your company</h3><p><b>Org ▸ team ▸ agent ▸ user ▸ session.</b> Guardrails flow down; preferences stay personal; conflicts resolve the same way every time.</p></div>
              </article>

              <article className="nature-card reveal">
                <div className="nature">
                  <NatureBackdrop variant="forest" />
                  <div className="vignette trace">
                    <div><span className="c">recall</span>(<span className="d">"plan a team lunch with Ada"</span>)</div>
                    {/* stages_ms of one measured recall: Redis 8, EmbeddingGemma on CPU (log scale) */}
                    {[["embed_query", 1667], ["vector_search", 2.6], ["hydrate", 1.6], ["score", 0.19], ["arbitrate", 0.02]].map(([s, ms]) => (
                      <div className="bar-row" key={String(s)}><span className="d">{s}</span><i style={{ inlineSize: `${Math.max(3, (Math.log10(Number(ms) * 100 + 1) / Math.log10(166701)) * 62)}%` }} /><span>{Number(ms) >= 10 ? Math.round(Number(ms)) : Number(ms)} ms</span></div>
                    ))}
                    <div style={{ marginTop: 10 }}><span className="c">→</span> 2 memories · 1 suppressed · <span className="c">full trace</span></div>
                    <div className="d">diet 0.81 = 0.75·sim + 0.15·recency + 0.10·conf + 0.20·utility</div>
                  </div>
                </div>
                <div><h3>Every recall explains itself</h3><p><b>Scores, stage timings and suppressions</b> come back with each result. Here, embedding the question is the whole cost, and the trace says so.</p></div>
              </article>
            </div>
          </div>
        </section>

        {/* ---------------------------------------------------------- brain principles */}
        <section className="sec" id="principles">
          <div className="wrap">
            <Head kicker="First principles" title={<>Borrowed from the one system that already remembers well.</>}>
              Brains don’t store everything. They capture quickly, consolidate during sleep, keep what’s reinforced and
              let the rest fade. Everstate is built on the same division of labour.
            </Head>
            <div className="brain-grid">
              <div className="brain-art reveal"><Brain active={region} /></div>
              <div className="principles reveal" role="list">
                {PRINCIPLES.map((p) => (
                  <div key={p.key} role="listitem" tabIndex={0} className={`principle ${region === p.key ? "on" : ""}`}
                    onMouseEnter={() => setRegion(p.key)} onFocus={() => setRegion(p.key)}>
                    <Pictogram name={p.icon} />
                    <div><h4>{p.title}<span>{p.brain}</span></h4><p>{p.body}</p></div>
                  </div>
                ))}
              </div>
            </div>
          </div>
        </section>

        {/* ---------------------------------------------------------- use cases */}
        <section className="sec" id="uses">
          <div className="wrap">
            <Head kicker="Use cases" title="What teams build with Everstate." stack />
            <div className="uses">
              <article className="use big reveal">
                <Pictogram name="support" size={5} />
                <h3>Support agents that recognise people</h3>
                <p>Returning customers never repeat themselves. The assistant picks up where the last conversation ended, and forgets on request.</p>
                <div className="ui">
                  <div className="ui-row"><span className="k">customer · priya</span><span className="pill now">recalled</span></div>
                  <div className="ui-row" style={{ display: "block" }}>
                    <div style={{ color: "#6f6d66" }}>“Hi, it’s Priya again. My order still hasn’t arrived.”</div>
                    <div style={{ marginTop: 8 }}>The replacement for order #4821 from last Tuesday hasn’t shipped either. I’ve escalated it; you’ll hear back by 5 pm.</div>
                  </div>
                  <div className="ui-row"><span className="k">from session s-88 · 6 days ago</span></div>
                </div>
              </article>
              <article className="use reveal">
                <Pictogram name="code" size={5} />
                <h3>Coding agents with house rules</h3>
                <p>Conventions like “run tests with uv” and “never commit secrets” follow every agent into every repo.</p>
              </article>
              <article className="use reveal">
                <Pictogram name="company" size={5} />
                <h3>A company brain</h3>
                <p>Decisions and context from conversations, transcripts and agent tool calls, scoped by team and permissioned by default.</p>
              </article>
              <article className="use reveal">
                <Pictogram name="person" size={5} />
                <h3>Personal assistants that learn</h3>
                <p>Small preferences from past sessions quietly shape better answers, without anyone writing a profile.</p>
              </article>
              <article className="use reveal">
                <Pictogram name="rules" size={5} />
                <h3>Regulated teams</h3>
                <p>Provenance on every memory, approvals for shared ones, and deletion receipts for every “forget me”.</p>
              </article>
            </div>
          </div>
        </section>

        {/* ---------------------------------------------------------- benchmarks */}
        <section className="sec" id="benchmarks">
          <div className="wrap">
            <Head kicker="Benchmarks" title="Measured, not promised.">
              40 questions reworded so they share almost no words with the memory that answers them, hidden among 200
              look-alike memories, plus 56 calibration questions memory cannot answer and a held-out set written separately. With samples
              this small, read the confidence interval, not the point. Reproduce it with{" "}
              <span className="mono">make bench-full</span>.
            </Head>
            <div className="bench">
              <div className="chart reveal">
                <h3>Finding the right memory</h3>
                <p className="sub">Top-1 recall on reworded questions among 240 memories (higher is better)</p>
                {[["EmbeddingGemma, unified engine", 0.68, true], ["Keyword hashing, no model", 0.15, false]].map(([l, v, c]) => (
                  <div className="hbar" key={String(l)}><span>{l}</span><div className="track"><div className={`fill ${c ? "clay" : ""}`} style={{ transform: `scaleX(${v})` }} /></div><span className="v">{Number(v).toFixed(2)}</span></div>
                ))}
                <p className="sub" style={{ marginTop: 18, marginBottom: 0 }}>95% intervals: 0.68 is [0.52, 0.80]; 0.15 is [0.07, 0.29]. Measured on 26 Dec 2026, in-process and on Redis 8 with the same result.</p>
              </div>
              <div className="chart reveal">
                <h3>Staying fast as memory grows</h3>
                <p className="sub">Median retrieval time in milliseconds, before embedding the question (lower is better, log scale)</p>
                {[["Redis · 1k memories", 5.4, true], ["Redis · 10k memories", 10.4, true], ["Exact scan · 1k", 91.1, false], ["Exact scan · 10k", 563.0, false]].map(([l, v, c]) => (
                  <div className="hbar" key={String(l)}><span>{l}</span><div className="track"><div className={`fill ${c ? "clay" : ""}`} style={{ transform: `scaleX(${Math.log10(Number(v) + 1) / Math.log10(600)})` }} /></div><span className="v">{Number(v).toFixed(1)}</span></div>
                ))}
                <p className="sub" style={{ marginTop: 18, marginBottom: 0 }}>10× more memories roughly double Redis retrieval time; a brute-force scan gets 6× slower. Embedding a new question costs far more: about 2 s with EmbeddingGemma on CPU in Docker (1.9–2.1 s in the latest run), 0.2–0.3 s with its Q8 build. A repeated question is served from cache in about 1.5 ms.</p>
              </div>
            </div>
            <div className="gov">
              <div className="reveal"><b>82–86%</b><span>of unrelated questions return nothing on held-out sets at the calibrated EmbeddingGemma floor (was 4%). Every direct question is answered; half of indirect ones are missed</span></div>
              <div className="reveal"><b>0 of 3</b><span>fabricated candidates passed the grounding gate (scripted candidates, not a live model)</span></div>
              <div className="reveal"><b>3 of 3</b><span>hand-written scope conflicts resolved to the right rule</span></div>
              <div className="reveal"><b>1 of 40</b><span>versions left ACTIVE after 40 concurrent writes of one key across 4 engine replicas</span></div>
            </div>
            <p className="fine">
              MacBook (Apple silicon) shared with other workloads, Redis 8.2 in Docker. Retrieval latency: hashing embedder,
              1k and 10k memories, 25 Dec 2026. Quality and relevance: EmbeddingGemma through Ollama, 26 Dec 2026. Treat absolute
              numbers as indicative. A synthetic workload; public long-memory benchmarks are on the roadmap.
            </p>
          </div>
        </section>

        {/* ---------------------------------------------------------- infrastructure */}
        <section className="sec" id="infrastructure">
          <div className="wrap">
            <Head kicker="Infrastructure" title="Native to Google Cloud. Portable everywhere else.">
              One engine, one service. In production, Spanner is the single source of truth for memories, events and
              access facts, with exact vector search inside the same transactions. On a laptop, everything runs in Redis and Ollama.
            </Head>
            <div className="infra reveal"><InfraScene /></div>
            <div className="profiles">
              <div className="profile reveal"><code>profile = gcp</code><p>Spanner for memories, events and directory (exact KNN, ANN optional on Enterprise), Vertex AI embeddings and Gemini, Redis as an optional cache.</p></div>
              <div className="profile reveal"><code>profile = redis</code><p>Redis 8 or Valkey serves everything: store, vector index, cache, event stream and directory.</p></div>
              <div className="profile reveal"><code>profile = local</code><p>In-process with deterministic stand-ins. The full test suite runs with no cloud account.</p></div>
            </div>
            <p className="fine">The Google Cloud path is tested against the Cloud Spanner emulator and SDK fakes; it has not yet run in a live project.</p>
          </div>
        </section>

        {/* ---------------------------------------------------------- get started */}
        <section className="sec" id="get-started">
          <div className="wrap">
            <Head kicker="Get started" title={<>Clone it, run it, deploy it.</>}>
              Everstate ships as a repository, not a package. Clone it, run it on your laptop with no cloud account, then deploy
              the same image anywhere.
            </Head>
            <div className="steps">
              <div className="step reveal">
                <span className="step-n">1</span>
                <h3>Clone</h3>
                <p>You need Python 3.11+, <code>uv</code> and Node 20.19+.</p>
                <Terminal title="terminal" code={CLONE} plain wrap />
              </div>
              <div className="step reveal">
                <span className="step-n">2</span>
                <h3>Run locally</h3>
                <p>The default local profile keeps everything in memory with deterministic stand-ins, so nothing talks to a cloud.</p>
                <Terminal title="terminal" code={RUN} />
              </div>
              <div className="step reveal">
                <span className="step-n">3</span>
                <h3>Plug in an agent</h3>
                <p>Use the Python service, run the MCP server, or call the HTTP API. See your framework below.</p>
                <a className="btn btn-line btn-sm" href="#frameworks">Pick a framework</a>
              </div>
            </div>
            <h3 className="sub-h reveal">Deploy</h3>
            <div className="profiles">
              {DEPLOY.map((d) => (
                <div className="profile reveal" key={d.name}>
                  <div className="deploy-head"><b>{d.name}</b><span className="pill-tag">{d.tag}</span></div>
                  <p>{d.body}</p>
                  <Terminal title="terminal" code={d.code} plain />
                </div>
              ))}
            </div>
            <p className="fine">
              Never commit <code>.env</code>, service-account keys or <code>terraform.tfvars</code>; they are git-ignored. The container
              runs as a non-root user.
            </p>
          </div>
        </section>

        {/* ---------------------------------------------------------- frameworks */}
        <section className="sec" id="frameworks">
          <div className="wrap">
            <Head kicker="Frameworks" title={<>Works with the agent stack you already use.</>}>
              One engine, five doors: Google ADK, LangGraph, any MCP client, plain Python, or HTTP from any language. Agent
              integrations go through the same authorization as the dashboard, and what an agent writes waits for approval.
            </Head>
            <div className="code-win fw reveal">
              <div className="code-tabs" role="tablist" aria-label="Framework">
                {FRAMEWORKS.map((f) => (
                  <button key={f.id} role="tab" aria-selected={fw === f.id} onClick={() => setFw(f.id)}>{f.label}</button>
                ))}
              </div>
              <div className="fw-note">{framework.note}</div>
              <pre><code>{highlight(framework.code)}</code></pre>
              <div className="fw-foot"><CopyButton text={framework.code} label="copy snippet" /></div>
            </div>
          </div>
        </section>

        {/* ---------------------------------------------------------- developers */}
        <section className="sec" id="developers">
          <div className="wrap dev">
            <div className="reveal">
              <span className="kicker">Developers</span>
              <h2 className="serif" style={{ margin: "14px 0 0", font: "400 clamp(2.1rem,4vw,3.2rem)/1.04 var(--font-serif)", letterSpacing: "-0.03em" }}>
                Eight ports. Laws enforced by tests.
              </h2>
              <p className="muted" style={{ marginTop: 16 }}>
                The engine depends only on interfaces; every database and model is an adapter you can swap or write yourself.
                Storage adapters prove themselves with the same contract tests the built-ins pass.
              </p>
              <ul className="laws">
                <li><span><b>Tenant isolation.</b> No read, write or delete crosses an organisation.</span></li>
                <li><span><b>No ungated writes.</b> Consolidation only proposes; people promote.</span></li>
                <li><span><b>Supersede, never overwrite.</b> History stays auditable.</span></li>
                <li><span><b>Deletion reaches everything.</b> Store, index and caches, with a receipt.</span></li>
                <li><span><b>Learning is bounded.</b> Feedback moves ranking through one reported term.</span></li>
              </ul>
            </div>
            <div className="code-win reveal">
              <div className="code-tabs" role="tablist">
                {Object.keys(CODE).map((t) => (
                  <button key={t} role="tab" aria-selected={tab === t} onClick={() => setTab(t)}>{t}</button>
                ))}
              </div>
              <pre><code>{CODE[tab]}</code></pre>
            </div>
          </div>
        </section>

        {/* ---------------------------------------------------------- roadmap */}
        <section className="sec" id="roadmap">
          <div className="wrap">
            <Head kicker="Roadmap" title={<>Where this goes next.</>}>
              What is built is measured and tested. What follows is a plan, not a promise, ordered by what unlocks the next step.
            </Head>
            <ol className="road">
              {ROADMAP.map((r, i) => (
                <li className="road-item reveal" key={r.title}>
                  <span className="road-n">{String(i + 1).padStart(2, "0")}</span>
                  <div><h4>{r.title}<span className={`status ${r.status}`}>{r.status}</span></h4><p>{r.body}</p></div>
                </li>
              ))}
            </ol>
            <p className="fine">Want to help? Open an issue or a pull request on <a href={REPO} style={{ textDecoration: "underline" }}>GitHub</a>.</p>
          </div>
        </section>

        {/* ---------------------------------------------------------- cta */}
        <div className="wrap">
          <section className="cta reveal">
            <NatureBackdrop variant="dawn" />
            <div className="cta-in">
              <h2>Give your agents a memory worth trusting.</h2>
              <p>Open-source core, built for Google Cloud, and running on your laptop in minutes.</p>
              <div className="hero-actions" style={{ justifyContent: "center" }}>
                <a className="btn btn-ink" href="#get-started">Clone &amp; run</a>
                <a className="btn btn-line" href={REPO}>View on GitHub</a>
              </div>
            </div>
          </section>
        </div>
      </main>

      <footer>
        <div className="wrap foot">
          <a className="brand" href="#top"><Mark /><span className="brand-name">Everstate</span></a>
          <span>Memory infrastructure for AI agents · © 2026</span>
        </div>
      </footer>
    </>
  );
}
