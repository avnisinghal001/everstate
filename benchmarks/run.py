"""Everstate benchmark runner.

    python -m benchmarks.run                                   # quick: hashing embedder, local + redis
    python -m benchmarks.run --embedders hashing,ollama        # + real semantic model (EmbeddingGemma)
    python -m benchmarks.run --scale 1000,10000                # latency scaling per backend
    python -m benchmarks.run --suites relevance --embedders ollama --backends local --distractors 200

Suites
  quality       recall@1, recall@5, MRR for 40 paraphrased questions hidden among distractors,
                with 95% Wilson confidence intervals (n=40 is small: read the interval, not the point)
  latency       remember throughput; query embedding; retrieval (cache off, embedding excluded);
                end-to-end recall (uncached embedding + retrieval); cached recall
  relevance     answerable vs unanswerable questions (TARGETS + NEGATIVES among distractors, and
                PROFILE + PROFILE_NEGATIVES on their own): how often the answer is returned, how
                often an unanswerable question returns nothing, how many unrelated memories come
                back; plus the Youden-optimal relevance floor for the embedding model
  precedence    fraction of scope-conflict cases resolved to the expected scope
  consolidation grounding gate on a *scripted* candidate list (it tests the gate, not a real LLM)
  concurrency   N concurrent writers of one key through separate engine instances on a shared
                backend (simulates several service replicas): exactly one ACTIVE version must remain

Results: benchmarks/results/<timestamp>.json and benchmarks/results/latest.md, with pinned
embedding model ids, dimensions, backend engines, hardware and library versions.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import math
import os
import pathlib
import platform
import time
import uuid
from typing import Any

from everstate import Everstate, MemoryKind, Scope, Settings, __version__
from everstate.ports import LLMRequest, LLMResponse

from .datasets import (CALIBRATION_MULTI, CONSOLIDATION_CANDIDATES, CONSOLIDATION_LOG, HELDOUT_MEMORIES, HELDOUT_NEGATIVES,
                       HELDOUT_QUESTIONS, NEGATIVES, ORG_TONE, PRECEDENCE, PROFILE, PROFILE_INDIRECT, PROFILE_NEGATIVES,
                       TARGETS, distractors)

RESULTS = pathlib.Path(__file__).parent / "results"
TENANT, ACTOR = "bench", "bench@everstate.dev"
USER, ORG, TEAM = Scope.parse("user:ada"), Scope.parse("org:bench"), Scope.parse("team:platform")


QUANT = "Q8"


def settings_for(backend: str, embedder: str, dims: int, redis_url: str) -> Settings:
    s = Settings(profile="redis" if backend == "redis" else "local", embedder=embedder,
                 cache="none" if backend == "local-nocache" else "")
    s.embedding.dimensions = dims
    s.redis.url = redis_url
    s.redis.vectorset_quant = QUANT
    s.redis.key_prefix = f"bench-{uuid.uuid4().hex[:6]}"
    return s


def wilson(successes: float, n: int, z: float = 1.96) -> list[float]:
    """95% Wilson score interval for a binomial proportion."""
    if n == 0:
        return [0.0, 1.0]
    p = successes / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [round(max(0.0, centre - half), 3), round(min(1.0, centre + half), 3)]


def pct(values: list[float], q: float) -> float:
    values = sorted(values)
    return round(values[min(len(values) - 1, int(q * len(values)))], 3)


async def load(es: Everstate, n_distractors: int) -> float:
    started = time.perf_counter()
    batch = [(k, kind, text) for k, kind, text, _ in TARGETS]
    batch += [(k, "fact", t) for k, t in distractors(n_distractors)]
    from everstate.domain import Memory, Provenance

    mems = [Memory(tenant_id=TENANT, scope=USER, kind=MemoryKind(kind), key=k, content=text,
                   provenance=Provenance("bench", ACTOR)) for k, kind, text in batch]
    for i in range(0, len(mems), 200):
        await es.remember_many(TENANT, ACTOR, mems[i:i + 200])
    return len(mems) / (time.perf_counter() - started)


async def quality(es: Everstate) -> dict[str, Any]:
    r1 = r5 = rr = 0.0
    misses = []
    for key, _, _, question in TARGETS:
        res = await es.recall(TENANT, question, scopes=[USER], k=5, use_cache=False)
        keys = [sm.memory.key for sm in res.memories]
        rank = keys.index(key) + 1 if key in keys else None
        r1 += rank == 1
        r5 += rank is not None
        rr += 1 / rank if rank else 0
        if rank != 1:
            misses.append({"key": key, "got": keys[:1]})
    n = len(TARGETS)
    return {"recall@1": round(r1 / n, 3), "recall@1_ci95": wilson(r1, n), "recall@5": round(r5 / n, 3),
            "recall@5_ci95": wilson(r5, n), "mrr": round(rr / n, 3), "n": n, "misses": misses[:10]}


PREVIOUS_DEFAULT_FLOOR = 0.1   # the single global floor used for every model before calibration
Question = tuple[str, frozenset[str], str]   # (question, relevant memory keys, type: direct / indirect / multi)


async def _relevance_set(es: Everstate, tenant: str, scope: Scope, answerable: list[Question],
                         unanswerable: list[str]) -> dict[str, Any]:
    """Recall every question through the engine at its effective floor (recall cache off), and
    record raw similarities (floor 0) so other floors are evaluated exactly as `score` applies
    them (similarity >= floor, then the top k)."""
    recall_settings, latencies = es.rt.settings.recall, []

    async def keys(question: str, **kw: Any) -> list[tuple[float, str]]:
        res = await es.recall(tenant, question, scopes=[scope], use_cache=False, **kw)
        latencies.append(res.latency_ms)
        return [(sm.similarity, sm.memory.key) for sm in res.memories]

    engine = [([k for _, k in await keys(q)], rel, typ) for q, rel, typ in answerable]
    engine_neg = [len(await keys(q)) for q in unanswerable]
    configured, recall_settings.min_similarity = recall_settings.min_similarity, 0.0
    try:
        raw = {"k": recall_settings.k, "pos": [(await keys(q, k=50), rel, typ) for q, rel, typ in answerable],
               "neg": [await keys(q, k=50) for q in unanswerable]}
    finally:
        recall_settings.min_similarity = configured
    out = {"answerable": len(answerable), "unanswerable": len(unanswerable),
           "engine": _metrics(engine, engine_neg),
           "recall_latency_ms": {"p50": pct(latencies, .5), "p95": pct(latencies, .95)}}
    return {**out, "_raw": raw}


def _metrics(pos: list[tuple[list[str], frozenset[str], str]], neg_counts: list[int]) -> dict[str, Any]:
    """Context quality: a relevant memory missed and an irrelevant one returned count the same (F1)."""
    tp = fn = fp = hit = complete = 0
    by_type: dict[str, list[int]] = {}
    for got, rel, typ in pos:
        found = len(set(got) & rel)
        tp, fn, fp = tp + found, fn + len(rel) - found, fp + len(set(got) - rel)
        hit, complete = hit + (found > 0), complete + (found == len(rel))
        t = by_type.setdefault(typ, [0, 0])
        t[0], t[1] = t[0] + found, t[1] + len(rel)
    fp_neg = sum(neg_counts)
    return {"f1": round(2 * tp / (2 * tp + fp + fp_neg + fn), 3) if tp else 0.0,
            "answer_recall": round(tp / (tp + fn), 3), "answer_recall_ci95": wilson(tp, tp + fn),
            "precision": round(tp / (tp + fp + fp_neg), 3) if tp + fp + fp_neg else 0.0,
            "recall_by_type": {k: round(a / b, 3) for k, (a, b) in sorted(by_type.items())},
            "question_hit": round(hit / len(pos), 3), "all_relevant_found": round(complete / len(pos), 3),
            "unrelated_per_answerable": round(fp / len(pos), 2),
            "unanswerable_empty": round(sum(n == 0 for n in neg_counts) / len(neg_counts), 3),
            "unanswerable_empty_ci95": wilson(sum(n == 0 for n in neg_counts), len(neg_counts)),
            "memories_per_unanswerable": round(fp_neg / len(neg_counts), 2)}


def _at_floor(raw: dict[str, Any], floor: float) -> dict[str, Any]:
    k = raw["k"]
    pos = [([kk for s, kk in hits if s >= floor][:k], rel, typ) for hits, rel, typ in raw["pos"]]
    return _metrics(pos, [min(k, sum(s >= floor for s, _ in hits)) for hits in raw["neg"]])


def youden_floor(raws: list[dict[str, Any]]) -> dict[str, Any]:
    """The floor maximising J = (relevant memories kept) + (unanswerable questions left empty) - 1,
    on the calibration sets only; ties go to the lower floor (keep answers)."""
    pos = [next((s for s, kk in hits if kk == key), 0.0) for raw in raws for hits, rel, _ in raw["pos"] for key in rel]
    neg = [max((s for s, _ in hits), default=0.0) for raw in raws for hits in raw["neg"]]
    best = (-2.0, 0.0)
    for t in [i / 100 for i in range(5, 96)]:
        j = sum(p >= t for p in pos) / len(pos) + sum(n < t for n in neg) / len(neg) - 1
        if j > best[0] + 1e-9:
            best = (j, t)
    return {"floor": best[1], "youden_j": round(best[0], 3), "relevant_pairs": len(pos), "unanswerable": len(neg)}


async def relevance(es: Everstate, n_distractors: int) -> dict[str, Any]:
    """Calibration sets choose the floor; held-out sets (another person and workplace, written
    separately) only evaluate it."""
    from everstate.config import min_similarity_for
    from everstate.domain import Memory, Provenance

    floor, source = min_similarity_for(es.rt.embedder.model_id, es.rt.settings.recall.min_similarity)

    async def load_tenant(tenant: str, rows: list[tuple[str, str, str]]) -> None:
        mems = [Memory(tenant_id=tenant, scope=USER, kind=MemoryKind(kind), key=k, content=text,
                       provenance=Provenance("bench", ACTOR)) for k, kind, text in rows]
        for i in range(0, len(mems), 200):
            await es.remember_many(tenant, ACTOR, mems[i:i + 200])

    noise = [(k, "fact", t) for k, t in distractors(n_distractors)]
    await load_tenant(f"{TENANT}-profile", [(k, "fact", text) for k, text, _ in PROFILE])
    await load_tenant(f"{TENANT}-heldout", list(HELDOUT_MEMORIES))
    await load_tenant(f"{TENANT}-heldout-noise", [*HELDOUT_MEMORIES, *noise])
    held_q = [(q, rel, typ) for typ, q, rel in HELDOUT_QUESTIONS]
    held_n = [q for _, q in HELDOUT_NEGATIVES]
    calibration = {
        "targets_among_distractors": await _relevance_set(
            es, TENANT, USER, [(q, frozenset({k}), "indirect") for k, _, _, q in TARGETS]
            + [(q, rel, "multi") for q, rel in CALIBRATION_MULTI], [q for _, q in NEGATIVES]),
        "profile": await _relevance_set(
            es, f"{TENANT}-profile", USER, [(q, frozenset({k}), "direct") for k, _, q in PROFILE]
            + [(q, rel, "indirect") for q, rel in PROFILE_INDIRECT], PROFILE_NEGATIVES),
    }
    held_out = {
        "heldout": await _relevance_set(es, f"{TENANT}-heldout", USER, held_q, held_n),
        "heldout_among_distractors": await _relevance_set(es, f"{TENANT}-heldout-noise", USER, held_q, held_n),
    }
    calibrated = youden_floor([st["_raw"] for st in calibration.values()])
    for st in [*calibration.values(), *held_out.values()]:
        raw = st.pop("_raw")
        st["previous_default"] = _at_floor(raw, PREVIOUS_DEFAULT_FLOOR)
        st["at_youden_floor"] = _at_floor(raw, calibrated["floor"])
    return {"floor": floor, "floor_source": source, "previous_default_floor": PREVIOUS_DEFAULT_FLOOR,
            "youden_on_calibration": calibrated, "calibration": calibration, "held_out": held_out}


async def latency(es: Everstate, rounds: int) -> dict[str, Any]:
    questions = [q for *_, q in TARGETS]
    cold, warm = [], []
    for i in range(rounds):
        q = questions[i % len(questions)]
        cold.append((await es.recall(TENANT, q, scopes=[USER], use_cache=False)).latency_ms)
        await es.recall(TENANT, q, scopes=[USER])                       # populate cache
        warm.append((await es.recall(TENANT, q, scopes=[USER])).latency_ms)
    from everstate.serving import unwrap

    inner = unwrap(es.rt.embedder)    # the raw model: no embedding cache, no retry wrapper
    embed, e2e = [], []
    for i in range(min(rounds, 20)):
        t0 = time.perf_counter()
        await inner.embed([f"{questions[i % len(questions)]} #{uuid.uuid4().hex[:4]}"])
        embed.append((time.perf_counter() - t0) * 1000)
        e2e.append(embed[-1] + cold[i % len(cold)])
    return {"query_embed_ms": {"p50": pct(embed, .5), "p95": pct(embed, .95)},
            "recall_cold_ms": {"p50": pct(cold, .5), "p95": pct(cold, .95), "p99": pct(cold, .99)},
            "recall_e2e_ms": {"p50": pct(e2e, .5), "p95": pct(e2e, .95)},
            "recall_warm_ms": {"p50": pct(warm, .5), "p95": pct(warm, .95), "p99": pct(warm, .99)}}


async def precedence(es: Everstate) -> dict[str, Any]:
    await es.remember(TENANT, ACTOR, scope=ORG, key="tone", kind=MemoryKind.PREFERENCE, content=ORG_TONE)
    correct = 0
    for key, g_scope, g_text, _p_scope, p_text, query, expected in PRECEDENCE:
        if g_text:
            await es.remember(TENANT, ACTOR, scope=ORG if g_scope == "org" else TEAM, key=key,
                              kind=MemoryKind.GUARDRAIL, content=g_text)
        await es.remember(TENANT, ACTOR, scope=USER, key=key, kind=MemoryKind.PREFERENCE, content=p_text)
        res = await es.recall(TENANT, query, scopes=[ORG, TEAM, USER], use_cache=False)
        winner = next((sm.memory.scope.level.value for sm in res.memories if sm.memory.key == key), None)
        correct += winner == expected
    return {"accuracy": round(correct / len(PRECEDENCE), 3), "cases": len(PRECEDENCE)}


class _ScriptedLLM:
    model_id = "scripted-candidates"

    async def generate(self, request: LLMRequest) -> LLMResponse:
        return LLMResponse(text=json.dumps({"memories": CONSOLIDATION_CANDIDATES}), model_id=self.model_id)


async def consolidation(es: Everstate) -> dict[str, Any]:
    es.rt.llm = _ScriptedLLM()
    for line in CONSOLIDATION_LOG:
        await es.observe(TENANT, ACTOR, line, session_id="bench-session")
    state = await es.end_session(TENANT, ACTOR, "bench-session", target=Scope.parse("user:maya"))
    accepted = {p.key for p in state.proposals}
    should = {c["key"] for c in CONSOLIDATION_CANDIDATES if c["grounded"] and c["confidence"] >= 0.6}
    fabricated = {c["key"] for c in CONSOLIDATION_CANDIDATES if not c["grounded"]}
    tp = len(accepted & should)
    return {"precision": round(tp / len(accepted), 3) if accepted else 1.0,
            "recall": round(tp / len(should), 3) if should else 1.0,
            "fabricated_accepted": sorted(accepted & fabricated), "candidates": len(CONSOLIDATION_CANDIDATES)}


async def concurrency(backend: str, dims: int, redis_url: str, writers: int = 40, replicas: int = 4) -> dict[str, Any]:
    """Writers spread over `replicas` engine instances. For `local` each instance has its own
    in-process store, so only one replica is meaningful; Redis is shared like production."""
    from everstate.domain import MemoryStatus

    replicas = replicas if backend == "redis" else 1
    base = settings_for(backend, "hashing", dims, redis_url)
    engines = []
    for _ in range(replicas):
        s = base.model_copy(deep=True)
        engines.append(Everstate.from_settings(s))
    started = time.perf_counter()
    await asyncio.gather(*(engines[i % replicas].remember(TENANT, ACTOR, scope=USER, key="contended",
                                                          content=f"Contended value {i}.") for i in range(writers)))
    elapsed = time.perf_counter() - started
    rows = await engines[0].rt.store.find(TENANT, key="contended", limit=10_000)
    for es in engines:
        await es.aclose()
    return {"writers": writers, "replicas": replicas, "versions": len(rows),
            "active": sum(m.status is MemoryStatus.ACTIVE for m in rows), "writes_per_s": round(writers / elapsed, 1)}


SUITES = ("quality", "latency", "relevance", "precedence", "consolidation", "concurrency")


async def run_one(backend: str, embedder: str, dims: int, n_distractors: int, rounds: int, redis_url: str,
                  suites: tuple[str, ...] = SUITES) -> dict[str, Any]:
    s = settings_for(backend, embedder, dims, redis_url)
    async with Everstate.from_settings(s) as es:
        throughput = await load(es, n_distractors)
        out: dict[str, Any] = {
            "backend": backend, "embedder": embedder, "embedding_model": es.rt.embedder.model_id,
            "dimensions": dims, "index_engine": getattr(es.rt.index, "engine", "exact-bruteforce"),
            "corpus": len(TARGETS) + n_distractors, "remember_per_s": round(throughput, 1),
        }
        if "quality" in suites:
            out["quality"] = await quality(es)
        if "latency" in suites:
            out["latency"] = await latency(es, rounds)
        if "relevance" in suites:
            out["relevance"] = await relevance(es, n_distractors)
        if "precedence" in suites:
            out["precedence"] = await precedence(es)
        if "consolidation" in suites:
            out["consolidation"] = await consolidation(es)
    if "concurrency" in suites:
        out["concurrency"] = await concurrency(backend, dims, redis_url)
    return out


def markdown_relevance(runs: list[dict[str, Any]]) -> list[str]:
    lines = ["", "Relevance: answerable questions (direct, indirect, several relevant memories) should return their memories,",
             "unanswerable ones nothing. Calibration sets choose the floor; held-out sets (another person, written separately)",
             f"only evaluate it. F1 counts a missed and an irrelevant memory equally. Floor {PREVIOUS_DEFAULT_FLOOR} = the previous global default.", "",
             "| backend | model | set | floor | F1 | answer recall [95% CI] | indirect / multi recall | precision | unrelated per answerable | unanswerable empty [95% CI] | recall p50 | at floor 0.1: F1 / recall / empty |",
             "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|"]
    for r in runs:
        rel = r.get("relevance")
        if not rel:
            continue
        for group in ("calibration", "held_out"):
            for name, st in rel[group].items():
                e, prev = st["engine"], st["previous_default"]
                ca, ce, bt = e["answer_recall_ci95"], e["unanswerable_empty_ci95"], e["recall_by_type"]
                lines.append(f"| {r['backend']} | {r['embedding_model']} | {group}: {name} ({st['answerable']} / {st['unanswerable']}) | "
                             f"{rel['floor']} ({rel['floor_source']}) | {e['f1']:.2f} | {e['answer_recall']:.0%} [{ca[0]:.0%}, {ca[1]:.0%}] | "
                             f"{bt.get('indirect', 0):.0%} / {bt.get('multi', 0):.0%} | {e['precision']:.0%} | {e['unrelated_per_answerable']} | "
                             f"{e['unanswerable_empty']:.0%} [{ce[0]:.0%}, {ce[1]:.0%}] | {st['recall_latency_ms']['p50']} ms | "
                             f"{prev['f1']:.2f} / {prev['answer_recall']:.0%} / {prev['unanswerable_empty']:.0%} |")
        y = rel["youden_on_calibration"]
        lines.append(f"| {r['backend']} | {r['embedding_model']} | Youden-optimal floor on calibration ({y['relevant_pairs']} pairs / {y['unanswerable']}) | "
                     f"{y['floor']} (J = {y['youden_j']}) | | | | | | | | |")
    return lines


def markdown(report: dict[str, Any]) -> str:
    runs = report["runs"]
    lines = [f"Run {report['timestamp']} · everstate {report['everstate']} · {report['machine']} · Redis vector quantization {report.get('redis_vectorset_quant')}"]
    if any("quality" in r and "latency" in r for r in runs):
        lines += ["", "Retrieve = vector search + hydrate + score + arbitrate with the recall cache off and the query embedding excluded.",
                  "End-to-end = an uncached query embedding plus retrieval: what a first-time question costs.",
                  f"Quality: {len(TARGETS)} hand-written paraphrase questions; brackets are 95% Wilson intervals.", "",
                  "| backend | embedder (model, dims) | corpus | recall@1 [95% CI] | recall@5 [95% CI] | MRR | query embed p50 | retrieve p50 / p95 | end-to-end p50 / p95 | cached recall p50 | remember/s |",
                  "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in runs:
        if "quality" not in r or "latency" not in r:
            continue
        q, lat = r["quality"], r["latency"]
        ci1, ci5 = q["recall@1_ci95"], q["recall@5_ci95"]
        lines.append(f"| {r['backend']} ({r['index_engine']}) | {r['embedding_model']}, {r['dimensions']} | {r['corpus']:,} | "
                     f"{q['recall@1']:.2f} [{ci1[0]:.2f}, {ci1[1]:.2f}] | {q['recall@5']:.2f} [{ci5[0]:.2f}, {ci5[1]:.2f}] | "
                     f"{q['mrr']:.2f} | {lat['query_embed_ms']['p50']} ms | "
                     f"{lat['recall_cold_ms']['p50']} / {lat['recall_cold_ms']['p95']} ms | "
                     f"{lat['recall_e2e_ms']['p50']} / {lat['recall_e2e_ms']['p95']} ms | {lat['recall_warm_ms']['p50']} ms | "
                     f"{r['remember_per_s']:,.{1 if r['remember_per_s'] < 10 else 0}f} |")
    lines += markdown_relevance(runs)
    gov = runs[0]
    if "precedence" in gov and "consolidation" in gov:
        lines += ["", f"Scope precedence: {gov['precedence']['accuracy']:.0%} of {gov['precedence']['cases']} hand-written cases. "
                  f"Consolidation gate on a scripted list of {gov['consolidation']['candidates']} candidates (no real LLM): "
                  f"precision {gov['consolidation']['precision']:.0%}, recall {gov['consolidation']['recall']:.0%}, "
                  f"fabricated accepted: {gov['consolidation']['fabricated_accepted'] or 'none'}."]
    if any("concurrency" in r for r in runs):
        lines += ["", "| backend | concurrent writers | engine replicas | versions stored | ACTIVE versions | writes/s |",
                  "|---|---:|---:|---:|---:|---:|"]
    for r in runs:
        if "concurrency" not in r:
            continue
        c = r["concurrency"]
        lines.append(f"| {r['backend']} | {c['writers']} | {c['replicas']} | {c['versions']} | {c['active']} | {c['writes_per_s']:,.0f} |")
    if report.get("scaling"):
        lines += ["", "| backend | corpus | recall p50 cold (ms) | p95 (ms) |", "|---|---:|---:|---:|"]
        for s in report["scaling"]:
            lines.append(f"| {s['backend']} ({s['index_engine']}) | {s['corpus']:,} | {s['p50']} | {s['p95']} |")
    return "\n".join(lines) + "\n"


async def scaling(backends: list[str], sizes: list[int], dims: int, redis_url: str) -> list[dict[str, Any]]:
    rows = []
    for backend in backends:
        for n in sizes:
            s = settings_for(backend, "hashing", dims, redis_url)
            async with Everstate.from_settings(s) as es:
                await load(es, n)
                lat = await latency(es, 40)
                rows.append({"backend": backend, "corpus": n + len(TARGETS),
                             "index_engine": getattr(es.rt.index, "engine", "exact-bruteforce"),
                             "p50": lat["recall_cold_ms"]["p50"], "p95": lat["recall_cold_ms"]["p95"]})
                print(f"  scaling {backend:6s} n={n:>6}: p50 {rows[-1]['p50']} ms")
    return rows


def _redis_up(url: str) -> bool:
    try:
        import redis

        return bool(redis.Redis.from_url(url, socket_connect_timeout=0.5).ping())
    except Exception:
        print(f"  (skipping redis: not reachable at {url})")
        return False


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--backends", default="local,redis")
    ap.add_argument("--embedders", default="hashing")
    ap.add_argument("--dims", type=int, default=768)
    ap.add_argument("--distractors", type=int, default=960)
    ap.add_argument("--rounds", type=int, default=80)
    ap.add_argument("--scale", default="", help="comma-separated corpus sizes for the scaling suite")
    ap.add_argument("--redis-url", default=os.environ.get("EVERSTATE_TEST_REDIS_URL", "redis://localhost:6379/0"))
    ap.add_argument("--vectorset-quant", default="Q8", choices=["Q8", "NOQUANT", "BIN"])
    ap.add_argument("--suites", default=",".join(SUITES), help=f"comma-separated subset of {', '.join(SUITES)}")
    a = ap.parse_args()
    suites = tuple(x for x in a.suites.split(",") if x)
    unknown = set(suites) - set(SUITES)
    if unknown:
        ap.error(f"unknown suites {sorted(unknown)}; choose from {SUITES}")
    global QUANT
    QUANT = a.vectorset_quant

    runs = []
    backends = [b for b in a.backends.split(",") if b != "redis" or _redis_up(a.redis_url)]
    for embedder in a.embedders.split(","):
        for backend in backends:
            print(f"▶ {backend} · {embedder}")
            runs.append(await run_one(backend, embedder, a.dims, a.distractors, a.rounds, a.redis_url, suites))
            if q := runs[-1].get("quality"):
                print(f"  recall@1 {q['recall@1']:.2f}  recall@5 {q['recall@5']:.2f}  MRR {q['mrr']:.2f}")
            if rel := runs[-1].get("relevance"):
                for group in ("calibration", "held_out"):
                    for name, st in rel[group].items():
                        e = st["engine"]
                        print(f"  {group} {name}: F1 {e['f1']:.2f}, answer recall {e['answer_recall']:.0%}, "
                              f"unanswerable empty {e['unanswerable_empty']:.0%} at floor {rel['floor']}")
    report = {
        "timestamp": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "everstate": __version__,
        "machine": f"{platform.system()} {platform.machine()} · Python {platform.python_version()}",
        "redis_vectorset_quant": QUANT,
        "runs": runs,
        "scaling": await scaling(backends, [int(x) for x in a.scale.split(",") if x], a.dims, a.redis_url)
        if a.scale else [],
    }
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / f"{report['timestamp'].replace(':', '')}.json").write_text(json.dumps(report, indent=2))
    (RESULTS / "latest.md").write_text(markdown(report))
    print("\n" + markdown(report))


if __name__ == "__main__":
    asyncio.run(main())
