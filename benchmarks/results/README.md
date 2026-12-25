# Benchmark results

Raw output of `python -m benchmarks.run` (JSON per run) and `latest.md`, the table for the most
recent run. Files are kept as evidence; read them with their engine version in mind.

| File | Engine | What it is |
|---|---|---|
| `2026-11-24T*.json` | 0.1.0 (pre-unification) | **Historical.** The only EmbeddingGemma runs (Recall@1 0.70). Measured before the unified engine, with non-atomic batched writes; not comparable for write throughput |
| `2026-12-25T113401Z.json`, `…113521Z.json`, `…113718Z.json` | 2.0.0 | Intermediate runs while fixing the write path in Phase 4 (versioned writes read every stored version; batches were serial). Kept to show the before and after |
| `2026-12-25T114739Z.json` | 2.0.0 | Final Phase 4 run (hashing embedder; Redis 8.2 Query Engine; 1k/10k scaling). Source of `latest.md` and of the README table |

All 2.0.0 runs used the lexical hashing embedder (Recall@1 0.15 is expected for it) on a laptop
shared with other workloads; treat absolute latencies as indicative.
