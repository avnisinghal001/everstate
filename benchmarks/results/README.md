# Benchmark results

Raw output of `python -m benchmarks.run` (JSON per run) and `latest.md`, the table for the most
recent run. Files are kept as evidence; read them with their engine version in mind.

| File | Engine | What it is |
|---|---|---|
| `2026-11-24T*.json` | 0.1.0 (pre-unification) | **Historical.** The only EmbeddingGemma runs (Recall@1 0.70). Measured before the unified engine, with non-atomic batched writes; not comparable for write throughput |
| `2026-12-25T113401Z.json`, `…113521Z.json`, `…113718Z.json` | 2.0.0 | Intermediate runs while fixing the write path in Phase 4 (versioned writes read every stored version; batches were serial). Kept to show the before and after |
| `2026-12-25T114739Z.json` | 2.0.0 | Final Phase 4 run (hashing embedder; Redis 8.2 Query Engine; 1k/10k scaling). Source of the scaling figures in the README and on the landing page |
| `2026-12-26T140327Z.json` | 2.0.0 | Manual-testing fixes: hashing **and EmbeddingGemma** (BF16, Ollama in Docker, CPU), in-process and Redis 8.2, 200 distractors, first `relevance` suite (calibrated floor 0.32) |
| `2026-12-26T154330Z.json` | 2.0.0 | Release-readiness pass: the same, with calibration and held-out relevance sets (direct, indirect, multi-memory, unanswerable), F1, precision and irrelevant context. Source of `latest.md` and of the README tables |

The 2026-12-25 runs used only the lexical hashing embedder (Recall@1 0.15 is expected for it). All
runs were on a laptop shared with other workloads; treat absolute latencies as indicative. EmbeddingGemma
query embedding varied between 0.7 s and 2.1 s per request across runs on the same machine, depending on load.
"Cached recall" includes the store re-validation of the hit only from the 2026-12-26 run on; earlier runs
measured it before validation and under-reported it.
