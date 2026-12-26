# Phase 7 cleanup report

Branch `unify/single-engine`, from `75ed31b` (baseline) to `500c854` plus the commit that updates this report.
Scope: remove dead code and duplication, simplify, correct claims and stale references, with no
new features and no intended change in behaviour. Nothing was pushed, merged or deployed, and no
cloud resources were touched.

## 1. Statistics

| Measure | Before (`75ed31b`) | After | Change |
|---|---:|---:|---:|
| Tracked files | 190 | 194 | +4 (see §2: three new files and this report) |
| Python lines (`src/everstate`, 51 → 52 files) | 7,467 | 7,505 | +38 |
| Python test lines (20 → 21 files) | 2,634 | 2,715 | +81 (new tests) |
| Test functions | 148 | 155 | +7, none removed |
| Dashboard source lines (`web/src`) | 7,988 | 7,256 | −732 |
| `web/src/styles/app.css` lines | 2,646 | 2,154 | −492 |
| TypeScript / TSX lines | 686 / 4,450 | 596 / 4,300 | −240 |
| Terraform lines | 968 | 936 | −32 |
| Dashboard JS bundle | 433.1 kB | 388.9 kB | −10% |
| Dashboard CSS bundle | 82.0 kB | 72.6 kB | −11% |
| Icons registered / imported | 84 | 40 | −44 |
| Diff over the phase (code, config, docs; excluding this report) | | | 49 files, +490 / −1,127 |

The Python package grew slightly. It gained a session router module, two service methods and
explanatory docstrings for the shared helpers, while losing more duplicated code than that.
Line count was not a target.

## 2. Removed and added files

| File | Change | Reason |
|---|---|---|
| `src/everstate/api/session.py` | added | Sign-in and sign-out endpoints moved out of the 135-line `create_app` factory |
| `tests/everstate/test_transcripts.py` | added | The transcript parser had no direct tests; added before refactoring it, and it passes on both the old and new parser |
| `benchmarks/results/README.md` | added | Labels which result files predate the unified engine |
| `CLEANUP_REPORT.md` | added | This report |
| `.ruff_cache/` | removed (untracked) | Left by static analysis; now ignored |

No tracked file was deleted. The legacy removal happened in Phase 3. Every remaining file has a
clear owner:
- **Code:** engine, adapters, API, MCP, ADK, CLI.
- **Interfaces:** dashboard, landing site.
- **Evidence:** tests, benchmarks.
- **Infrastructure:** Terraform, Docker, CI.
- **Documentation:** current docs plus labelled historical audits and research.

## 3. Dependencies

| Ecosystem | Result |
|---|---|
| Python core (`fastapi`, `uvicorn`, `pydantic`, `httpx`, `redis`, `cryptography`) | All imported by `src/everstate` |
| Python `gcp` extra (`google-cloud-spanner`, `google-genai`, `google-auth`, `requests`) | All used; `requests` is required by `google.auth.transport.requests` |
| Python `adk`, `mcp`, `dev` extras | All used |
| `uv.lock` / `requirements.txt` | `uv lock --check` passes; `requirements.txt` equals `uv export` (only the header comment differs) |
| Dashboard (`web/package.json`) | Every dependency used; `typescript` and `@types/*` are needed by `tsc -b` |
| Landing (`landing/package.json`) | Every dependency used |

No dependency was removed or upgraded, and no lockfile changed.

## 4. Changes by area

### Dead code removed
- **Python:**
  - `RedisVectorIndex` engines' `colocated_with_store` attribute;
  - `firebase.clear_account_state_cache`;
  - `pipeline/recall.py:explain`, which duplicated the trace the engine builds;
  - `GoogleSettings.region` and its `GOOGLE_CLOUD_REGION` alias (nothing read it), also dropped from the Cloud Run env;
  - an unused import and an unused loop variable in benchmarks.
- **Dashboard:**
  - components `IconButton`, `SectionHeader`, `Skeleton`;
  - hooks `useMutation`, `useInterval`, `useMediaQuery`;
  - utilities `asArray`, `firstString`, `formatPercent`, `titleCase`, `parseJson`, `fileSize`;
  - the unused `Api` type, 44 unused icons, unused React imports;
  - 74 CSS rules for panels removed in Phase 2 (AlphaEvolve archive, categories, extractors, jobs, old tree and table views).
- **Terraform:** five variables nothing referenced (`reasoning_model_name`, `otel_to_cloud`,
  `authorized_invoker_members`, `iap_header_name`, `iap_proxy_url`).

How dead code was identified:
- `ruff`, run through `uvx` and not added to the project (rules F, B, PLW, SIM, RET, PIE);
- `vulture`, cross-checked by hand against the registry's lazy string imports, FastAPI decorators,
  CLI entry points, the contract kit and public exports;
- TypeScript `--noUnusedLocals --noUnusedParameters`;
- a script matching CSS classes against every TSX/TS source.

Vulture flagged many symbols that are false positives (registry-loaded factories, route handlers,
pipeline-editing API, test fakes), and those were kept.

### Duplication removed
| Before | After |
|---|---|
| Three copies of the Redis `WATCH`/`MULTI` retry loop (versioned write, `update_many`, directory update), six levels deep | `adapters/redis/store.py:optimistic()` |
| `TX_RETRIES` defined in two Redis modules; four identical Redis `health()` bodies | One constant, one `ping()` |
| Two identical Spanner "select existing ids, then delete" transactions (memories, events) | `_delete_existing()` |
| Seven copies of the dashboard's error-message helper | `lib/api.ts:errorMessage()` |
| Research and reindex logic in route handlers (one route called the engine directly; one did its own admin check) | `MemoryService.research()` / `.reindex()`, so every authorization decision is in the service layer |
| The eight port names listed three times, in two different orders: `config.PORT_NAMES`, `registry.PORTS`, `runtime.COMPONENTS` | `everstate.ports.PORT_NAMES`, in the order configuration is displayed. `registry.PORTS` is now a name for the same tuple, `COMPONENTS` is gone, and a test pins the order and checks that every profile, the ephemeral table, `Settings`, `Runtime` and the registry cover exactly these ports |

### Simplifications
- `create_app` now only composes the app (lifespan, error handlers, auth middleware, health, SPA).
  - The session endpoints raise `HTTPException` instead of returning hand-built `JSONResponse`s with `type: ignore`.
- `transcripts.parse` is split into per-format readers with a single detection loop.
- Retry lambdas bind their loop variables explicitly (ruff B023). Behaviour is unchanged, because each was awaited within its iteration.
- `noUnusedLocals` and `noUnusedParameters` are enabled in `web/tsconfig.app.json`, so dead dashboard code now fails the type check.

### Claims and stale references corrected
- **Dashboard login page:** "consolidates it overnight", "no model call at recall time" (recall
  embeds the question) and "vector search answers in under 10 ms" are replaced with accurate
  descriptions.
- **Dashboard sidebar:** a hard-coded green "ready" status badge that reflected nothing is removed.
- **Landing hero:**
  - "recalled in about a millisecond" is removed: measured Redis retrieval is 3–7 ms before embedding the question;
  - "documents" is removed, because Everstate does not ingest documents;
  - "Dream cycle" becomes "consolidation", matching the dashboard.
- **PR template:** `make test-core` no longer exists.
- **Docs:** `docs/ADAPTERS.md` now says the Directory port also holds consolidation checkpoints.
- **Code:** the Redis store docstring no longer describes the removed "hot serving replica" and by-key WATCH.
- **Terraform:** `terraform.tfvars.example` described the "ADK 2.0 Multi-Agent Demo" and set removed variables; it is rewritten.

### Repository configuration
- `.gitignore`: one entry per pattern (14 were duplicated), grouped; ignores `.ruff_cache`.
- `.dockerignore` and `.gcloudignore`: exclude `landing/`, `docs/`, benchmark results and every
  `node_modules`. The image uses none of them, and `landing/node_modules` alone was about 80 MB per build or upload.
- Historical material is labelled:
  - `docs/research/continual-learning.md` (it describes the removed code);
  - `benchmarks/results/README.md` (which runs are pre-unification, which are intermediate Phase 4 runs, which backs `latest.md`);
  - the four audit documents were already labelled.

## 5. Behavioural changes

All of these are intentional and small:
1. **Retry backoff.** Redis `update_many` and directory updates now back off with jitter between lost `WATCH` races, as versioned writes already did. Only timing changes, never results.
2. **Product copy.** The login page, sidebar and landing page text changed as described above.
3. **Terraform interface.**
   - `model_name` has no default and must be set;
   - five variables are gone, so a `terraform.tfvars` that still sets them now gets an "undeclared variable" warning;
   - the Cloud Run service no longer receives `GOOGLE_CLOUD_REGION`, which nothing read.
4. **Build contexts.** Docker and gcloud contexts no longer include `landing/`, `docs/` or benchmark results.
5. **Text fix.** A scope holding one memory now says "1 memory".
6. **Port order (cosmetic).** The order shown to users is unchanged: `Settings.describe()`, `/api/v2/describe`, the System page and health's `config` block. Two other places now follow the same canonical order:
   - health's per-component keys, before: embedder, llm, store, …; now: store, index, cache, …; the dashboard shows these only in the raw JSON;
   - the registry's "expected one of" error text.

The sign-in endpoints return the same status codes and `{"detail": …}` bodies as before; the Firebase
security tests (28) pass unchanged.

## 6. Verification

| Check | Before | After |
|---|---|---|
| Full suite: in-process + Redis 8.2 + Spanner emulator | 210 passed, 5 skipped | **219 passed, 5 skipped** |
| Redis-backed tests only / Spanner emulator tests only | 61 passed, 1 skipped / 6 passed | 63 passed, 1 skipped / 6 passed |
| In-process only | 143 passed, 72 skipped | 150 passed, 74 skipped |
| Core-only install (no Google SDK, ADK or MCP) | 133 passed, 76 skipped | 140 passed, 78 skipped |
| Five independent regression tests (`test_everstate_review.py`) | 5 passed | 5 passed; byte-identical to the reviewer's copy (SHA-256 `b56be111…`), last changed only in `aafa861` |
| Test functions removed | | none (inventory diff of `pytest --collect-only`) |
| `ruff` (F, E9, B023, PLW2901) | 7 findings (5 B023, 1 F401, 1 PLW2901) | clean |
| Dashboard `tsc` (now with unused-symbol checks) + `vite build` | pass | pass |
| Landing `tsc` + `vite build` | pass | pass |
| `terraform fmt -check` + `validate` (1.9) | pass | pass |
| Docker image | builds; refuses ephemeral adapters on Cloud Run (exit 2) | same; serves `/api/health` and the dashboard |
| Workflow smoke test over HTTP | | sign in → chat → consolidate → idempotent repeat (0 new proposals) → promote → recall → forget (receipt covers events, embedding cache, index, store) → API key; `/api/v2/describe` adapter order unchanged |
| Headless-browser walkthrough of every page | | renders as before; only console error is the expected 401 on the login page |

Skips (full run):
- Ollama ×2, because no Ollama ran;
- live Qdrant and live Pinecone (no credentials);
- the in-process variant of the two-replica consolidation test.

Warnings: 6, all the existing Starlette `TestClient` per-request-cookie deprecation in `test_firebase.py`.

Benchmark (`python -m benchmarks.run`, hashing embedder, 1k memories, same laptop, minutes apart):

| | Recall@1 [95% CI] | Redis retrieve p50 / p95 | In-process retrieve p50 | Redis remember/s | 40 writers × 4 replicas |
|---|---:|---:|---:|---:|---:|
| Before | 0.15 [0.07, 0.29] | 3.7 / 5.1 ms | 61 ms | 686 | 1 ACTIVE of 40 |
| After (`500c854`) | 0.15 [0.07, 0.29] | 3.6 / 4.9 ms | 50 ms | 749 | 1 ACTIVE of 40 |

Quality and correctness are identical; latency differences are within run-to-run noise on a shared machine.

## 7. Remaining technical debt

- **Style-only `ruff` findings were not applied:** 69 in total: 31 UP035 and 26 UP037 (`typing` vs
  `collections.abc`, quoted annotations), 10 B905 (`zip(strict=)`), 2 B008 (frozen `Facts()` default). Rewriting them is churn without
  a maintainability gain; adopt `ruff` in CI first if wanted.
- **Large files:**
  - `web/src/styles/app.css` (2,154 lines; still contains generic utilities that nothing uses: `grid-3`, `table`, `progress`, `tnum`, `row-wrap`, `subtle`);
  - `web/src/pages/ChatPage.tsx` (593 lines, five stage components in one file);
  - `src/everstate/engine.py` (464 lines).
  None is complex, but each could be split.
- **Vendored design-system stylesheets** (`tokens.css`, `ui.css`, about 50 unused classes) were left intact
  on purpose: their headers state that the class names are the specification shared with other projects.
- **No automated UI tests**; the dashboard is verified by type check, build and a scripted walkthrough.
- All functional limitations listed in `docs/PROGRESS.md` ("Known limitations") are unchanged; this phase did not alter behaviour.

## 8. Items requiring human review

1. **Terraform interface:** `model_name` is now required, and five unused variables were removed. Check
   any existing `terraform.tfvars` or automation before the next `plan`.
2. **`EVERSTATE_CHAT_MODEL`**, a legacy alias for `EVERSTATE_LLM_MODEL`, is still accepted in
   `config.py` but documented nowhere. Keep it for old `.env` files, or remove it.
3. **Public but internally unused API**, kept because it is SDK surface:
   - `everstate.ports.Component` (documents the optional `health`/`aclose` hooks);
   - `Everstate.pipelines`, `Everstate.scopes()`;
   - `VerifiedIdentity.name`/`picture`, the token claims.
4. **Tailwind** is imported only for its base layer (preflight); the dashboard uses its own classes.
   Removing it would change the base styles, so it was kept. Decide deliberately.
5. **Legacy cloud data:** the BigQuery datasets and the legacy Spanner tables remain in Terraform so that
   no apply deletes data. Dropping them is a data decision, not a cleanup.
6. **Image versions:** `docker-compose.yml` uses `redis:8.4`, while CI and every verified run used `redis:8.2`.
   Pin one if reproducibility matters.
7. **Marketing metaphor:** the landing page's sleep/consolidation brain metaphor is kept as storytelling.
   Its factual claims were corrected.
