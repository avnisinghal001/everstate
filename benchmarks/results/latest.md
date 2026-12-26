Run 2026-12-26T14:03:27Z · everstate 2.0.0 · Darwin arm64 · Python 3.14.5 · Redis vector quantization Q8

Retrieve = vector search + hydrate + score + arbitrate with the recall cache off and the query embedding excluded.
End-to-end = an uncached query embedding plus retrieval: what a first-time question costs.
Quality: 40 hand-written paraphrase questions; brackets are 95% Wilson intervals.

| backend | embedder (model, dims) | corpus | recall@1 [95% CI] | recall@5 [95% CI] | MRR | query embed p50 | retrieve p50 / p95 | end-to-end p50 / p95 | cached recall p50 | remember/s |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| local (exact-bruteforce) | hashing-v1, 768 | 240 | 0.15 [0.07, 0.29] | 0.15 [0.07, 0.29] | 0.15 | 0.053 ms | 6.549 / 6.998 ms | 6.421 / 7.042 ms | 0.043 ms | 11,748 |
| redis (query_engine) | hashing-v1, 768 | 240 | 0.15 [0.07, 0.29] | 0.15 [0.07, 0.29] | 0.15 | 0.058 ms | 2.638 / 5.125 ms | 3.013 / 5.321 ms | 1.071 ms | 777 |
| local (exact-bruteforce) | embeddinggemma, 768 | 240 | 0.68 [0.52, 0.80] | 0.78 [0.62, 0.88] | 0.72 | 1744.24 ms | 8.311 / 10.328 ms | 1753.189 / 2365.733 ms | 0.047 ms | 1 |
| redis (query_engine) | embeddinggemma, 768 | 240 | 0.68 [0.52, 0.80] | 0.78 [0.62, 0.88] | 0.72 | 1399.96 ms | 6.36 / 10.391 ms | 1407.222 / 2761.168 ms | 2.142 ms | 1 |

Relevance: answerable questions should return their memory, unanswerable ones nothing. Engine = measured through recall at the effective floor; the previous global floor (0.1) is evaluated on the same raw similarities.

| backend | model | set | floor (source) | answer returned [95% CI] | answer @1 | unrelated per answerable | unanswerable empty [95% CI] | memories per unanswerable | with floor 0.1: answer / empty / unrelated |
|---|---|---|---|---:|---:|---:|---:|---:|---|
| local | hashing-v1 | targets_among_distractors (40 / 40) | 0.1 (default (uncalibrated)) | 15% [7%, 29%] | 15% | 2.98 | 18% [9%, 32%] | 2.8 | 15% / 18% / 2.98 |
| local | hashing-v1 | profile (8 / 16) | 0.1 (default (uncalibrated)) | 50% [22%, 78%] | 50% | 0.0 | 94% [72%, 99%] | 0.06 | 50% / 94% / 0.0 |
| local | hashing-v1 | Youden-optimal floor on these 48 / 56 questions | 0.26 (J = 0.065) | | | | | | |
| redis | hashing-v1 | targets_among_distractors (40 / 40) | 0.1 (default (uncalibrated)) | 15% [7%, 29%] | 15% | 2.98 | 18% [9%, 32%] | 2.8 | 15% / 18% / 2.98 |
| redis | hashing-v1 | profile (8 / 16) | 0.1 (default (uncalibrated)) | 50% [22%, 78%] | 50% | 0.0 | 94% [72%, 99%] | 0.06 | 50% / 94% / 0.0 |
| redis | hashing-v1 | Youden-optimal floor on these 48 / 56 questions | 0.26 (J = 0.065) | | | | | | |
| local | embeddinggemma | targets_among_distractors (40 / 40) | 0.32 (calibrated) | 78% [62%, 88%] | 68% | 1.62 | 80% [65%, 90%] | 0.42 | 90% / 0% / 7.1 |
| local | embeddinggemma | profile (8 / 16) | 0.32 (calibrated) | 100% [68%, 100%] | 100% | 0.25 | 81% [57%, 93%] | 0.31 | 100% / 0% / 6.25 |
| local | embeddinggemma | Youden-optimal floor on these 48 / 56 questions | 0.32 (J = 0.637) | | | | | | |
| redis | embeddinggemma | targets_among_distractors (40 / 40) | 0.32 (calibrated) | 78% [62%, 88%] | 68% | 1.62 | 80% [65%, 90%] | 0.42 | 90% / 0% / 7.1 |
| redis | embeddinggemma | profile (8 / 16) | 0.32 (calibrated) | 100% [68%, 100%] | 100% | 0.25 | 81% [57%, 93%] | 0.31 | 100% / 0% / 6.25 |
| redis | embeddinggemma | Youden-optimal floor on these 48 / 56 questions | 0.32 (J = 0.637) | | | | | | |

Scope precedence: 100% of 3 hand-written cases. Consolidation gate on a scripted list of 8 candidates (no real LLM): precision 100%, recall 100%, fabricated accepted: none.

| backend | concurrent writers | engine replicas | versions stored | ACTIVE versions | writes/s |
|---|---:|---:|---:|---:|---:|
| local | 40 | 1 | 40 | 1 | 8,610 |
| redis | 40 | 4 | 40 | 1 | 124 |
| local | 40 | 1 | 40 | 1 | 3,204 |
| redis | 40 | 4 | 40 | 1 | 76 |
