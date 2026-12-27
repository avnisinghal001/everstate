Run 2026-12-26T15:43:30Z · everstate 2.0.0 · Darwin arm64 · Python 3.14.5 · Redis vector quantization Q8

Retrieve = vector search + hydrate + score + arbitrate with the recall cache off and the query embedding excluded.
End-to-end = an uncached query embedding plus retrieval: what a first-time question costs.
Quality: 40 hand-written paraphrase questions; brackets are 95% Wilson intervals.

| backend | embedder (model, dims) | corpus | recall@1 [95% CI] | recall@5 [95% CI] | MRR | query embed p50 | retrieve p50 / p95 | end-to-end p50 / p95 | cached recall p50 | remember/s |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| local (exact-bruteforce) | hashing-v1, 768 | 240 | 0.15 [0.07, 0.29] | 0.15 [0.07, 0.29] | 0.15 | 0.049 ms | 6.357 / 12.373 ms | 6.402 / 12.425 ms | 0.049 ms | 11,746 |
| redis (query_engine) | hashing-v1, 768 | 240 | 0.15 [0.07, 0.29] | 0.15 [0.07, 0.29] | 0.15 | 0.047 ms | 2.053 / 4.318 ms | 2.105 / 4.397 ms | 0.839 ms | 854 |
| local (exact-bruteforce) | embeddinggemma, 768 | 240 | 0.68 [0.52, 0.80] | 0.78 [0.62, 0.88] | 0.72 | 2100.451 ms | 15.407 / 36.238 ms | 2118.557 / 3017.232 ms | 0.114 ms | 0.5 |
| redis (query_engine) | embeddinggemma, 768 | 240 | 0.68 [0.52, 0.80] | 0.78 [0.62, 0.88] | 0.72 | 1865.156 ms | 4.04 / 9.967 ms | 1881.389 / 2723.426 ms | 1.502 ms | 0.5 |

Relevance: answerable questions (direct, indirect, several relevant memories) should return their memories,
unanswerable ones nothing. Calibration sets choose the floor; held-out sets (another person, written separately)
only evaluate it. F1 counts a missed and an irrelevant memory equally. Floor 0.1 = the previous global default.

| backend | model | set | floor | F1 | answer recall [95% CI] | indirect / multi recall | precision | unrelated per answerable | unanswerable empty [95% CI] | recall p50 | at floor 0.1: F1 / recall / empty |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| local | hashing-v1 | calibration: targets_among_distractors (46 / 40) | 0.1 (default (uncalibrated)) | 0.08 | 25% [15%, 38%] | 15% / 58% | 5% | 3.33 | 18% [9%, 32%] | 6.574 ms | 0.08 / 25% / 18% |
| local | hashing-v1 | calibration: profile (15 / 16) | 0.1 (default (uncalibrated)) | 0.38 | 27% [11%, 52%] | 0% / 0% | 67% | 0.07 | 94% [72%, 99%] | 0.268 ms | 0.38 / 27% / 94% |
| local | hashing-v1 | held_out: heldout (26 / 22) | 0.1 (default (uncalibrated)) | 0.29 | 31% [18%, 49%] | 33% / 33% | 28% | 0.58 | 82% [62%, 93%] | 0.728 ms | 0.29 / 31% / 82% |
| local | hashing-v1 | held_out: heldout_among_distractors (26 / 22) | 0.1 (default (uncalibrated)) | 0.10 | 28% [16%, 45%] | 33% / 25% | 6% | 3.38 | 41% [23%, 61%] | 6.42 ms | 0.10 / 28% / 41% |
| local | hashing-v1 | Youden-optimal floor on calibration (67 pairs / 56) | 0.26 (J = 0.072) | | | | | | | | |
| redis | hashing-v1 | calibration: targets_among_distractors (46 / 40) | 0.1 (default (uncalibrated)) | 0.08 | 25% [15%, 38%] | 15% / 58% | 5% | 3.33 | 18% [9%, 32%] | 9.76 ms | 0.08 / 25% / 18% |
| redis | hashing-v1 | calibration: profile (15 / 16) | 0.1 (default (uncalibrated)) | 0.38 | 27% [11%, 52%] | 0% / 0% | 67% | 0.07 | 94% [72%, 99%] | 4.698 ms | 0.38 / 27% / 94% |
| redis | hashing-v1 | held_out: heldout (26 / 22) | 0.1 (default (uncalibrated)) | 0.29 | 31% [18%, 49%] | 33% / 33% | 28% | 0.58 | 82% [62%, 93%] | 4.741 ms | 0.29 / 31% / 82% |
| redis | hashing-v1 | held_out: heldout_among_distractors (26 / 22) | 0.1 (default (uncalibrated)) | 0.10 | 28% [16%, 45%] | 33% / 25% | 6% | 3.38 | 41% [23%, 61%] | 12.785 ms | 0.10 / 28% / 41% |
| redis | hashing-v1 | Youden-optimal floor on calibration (67 pairs / 56) | 0.26 (J = 0.072) | | | | | | | | |
| local | embeddinggemma | calibration: targets_among_distractors (46 / 40) | 0.32 (calibrated) | 0.39 | 77% [64%, 86%] | 78% / 75% | 26% | 2.11 | 80% [65%, 90%] | 13.259 ms | 0.13 / 88% / 0% |
| local | embeddinggemma | calibration: profile (15 / 16) | 0.32 (calibrated) | 0.62 | 67% [42%, 85%] | 29% / 0% | 59% | 0.13 | 81% [57%, 93%] | 812.007 ms | 0.13 / 100% / 0% |
| local | embeddinggemma | held_out: heldout (26 / 22) | 0.32 (calibrated) | 0.63 | 56% [39%, 72%] | 50% / 33% | 72% | 0.15 | 86% [67%, 95%] | 2.62 ms | 0.16 / 94% / 4% |
| local | embeddinggemma | held_out: heldout_among_distractors (26 / 22) | 0.32 (calibrated) | 0.42 | 56% [39%, 72%] | 50% / 33% | 34% | 1.19 | 82% [62%, 93%] | 11.006 ms | 0.12 / 75% / 4% |
| local | embeddinggemma | Youden-optimal floor on calibration (67 pairs / 56) | 0.34 (J = 0.568) | | | | | | | | |
| redis | embeddinggemma | calibration: targets_among_distractors (46 / 40) | 0.32 (calibrated) | 0.39 | 77% [64%, 86%] | 78% / 75% | 26% | 2.11 | 80% [65%, 90%] | 15.619 ms | 0.13 / 88% / 0% |
| redis | embeddinggemma | calibration: profile (15 / 16) | 0.32 (calibrated) | 0.62 | 67% [42%, 85%] | 29% / 0% | 59% | 0.13 | 81% [57%, 93%] | 1050.867 ms | 0.13 / 100% / 0% |
| redis | embeddinggemma | held_out: heldout (26 / 22) | 0.32 (calibrated) | 0.63 | 56% [39%, 72%] | 50% / 33% | 72% | 0.15 | 86% [67%, 95%] | 6.316 ms | 0.16 / 94% / 4% |
| redis | embeddinggemma | held_out: heldout_among_distractors (26 / 22) | 0.32 (calibrated) | 0.42 | 56% [39%, 72%] | 50% / 33% | 34% | 1.19 | 82% [62%, 93%] | 11.08 ms | 0.12 / 75% / 4% |
| redis | embeddinggemma | Youden-optimal floor on calibration (67 pairs / 56) | 0.34 (J = 0.568) | | | | | | | | |

Scope precedence: 100% of 3 hand-written cases. Consolidation gate on a scripted list of 8 candidates (no real LLM): precision 100%, recall 100%, fabricated accepted: none.

| backend | concurrent writers | engine replicas | versions stored | ACTIVE versions | writes/s |
|---|---:|---:|---:|---:|---:|
| local | 40 | 1 | 40 | 1 | 9,088 |
| redis | 40 | 4 | 40 | 1 | 106 |
| local | 40 | 1 | 40 | 1 | 2,969 |
| redis | 40 | 4 | 40 | 1 | 98 |
