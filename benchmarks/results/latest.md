Run 2026-12-25T11:47:39Z · everstate 2.0.0 · Darwin arm64 · Python 3.14.5 · Redis vector quantization Q8

Retrieve = vector search + hydrate + score + arbitrate with the recall cache off and the query embedding excluded.
End-to-end = an uncached query embedding plus retrieval: what a first-time question costs.
Quality: 40 hand-written paraphrase questions; brackets are 95% Wilson intervals.

| backend | embedder (model, dims) | corpus | recall@1 [95% CI] | recall@5 [95% CI] | MRR | query embed p50 | retrieve p50 / p95 | end-to-end p50 / p95 | cached recall p50 | remember/s |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| local (exact-bruteforce) | hashing-v1, 768 | 1,000 | 0.15 [0.07, 0.29] | 0.15 [0.07, 0.29] | 0.15 | 0.178 ms | 72.696 / 122.208 ms | 73.525 / 109.639 ms | 0.136 ms | 3,801 |
| redis (query_engine) | hashing-v1, 768 | 1,000 | 0.15 [0.07, 0.29] | 0.15 [0.07, 0.29] | 0.15 | 0.198 ms | 6.784 / 11.013 ms | 7.279 / 33.72 ms | 1.26 ms | 313 |

Scope precedence: 100% of 3 hand-written cases. Consolidation gate on a scripted list of 8 candidates (no real LLM): precision 100%, recall 100%, fabricated accepted: none.

| backend | concurrent writers | engine replicas | versions stored | ACTIVE versions | writes/s |
|---|---:|---:|---:|---:|---:|
| local | 40 | 1 | 40 | 1 | 2,176 |
| redis | 40 | 4 | 40 | 1 | 48 |

| backend | corpus | recall p50 cold (ms) | p95 (ms) |
|---|---:|---:|---:|
| local (exact-bruteforce) | 1,040 | 91.122 | 146.225 |
| local (exact-bruteforce) | 10,040 | 563.004 | 806.329 |
| redis (query_engine) | 1,040 | 5.372 | 8.409 |
| redis (query_engine) | 10,040 | 10.384 | 19.503 |
