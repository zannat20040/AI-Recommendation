
## Phase 1, slice 1: reuse the Pinecone index handle (branch perf/search-dedupe-pinecone)

Cause measured first: building `Pinecone()` + `Index()` per query cost 2-45 s for `Index()`
(it looks up the index host over the network) plus about 2.3 s for the query on a fresh
connection; a reused handle answers in about 0.4 s. One cold search makes about 22 queries.

Change: `_get_index` in `matching_retrieval.py` caches one handle per index. Also,
`_fetch_chunks_concurrently` returns early for an empty list instead of warming embeddings.

| Case (same fake student) | Before | After |
|---|---|---|
| Cold, first call of the process | 66.7 s | 63.7 s |
| Warm (cached) | 3.9 s | 4.3 s |
| Cold again | 24.5 s | 10.8 s |
| Thin match | 24.0 s | 19.6 s |

Same 5 universities in every cold run; the order changes between runs because the ranking
LLM reorders them. The "before" run did not print the university ids, so identical results
are supported by the unchanged 1470 passing tests, not by a direct before/after diff.
The first call is still slow: each index handle is built once per process (2-45 s each) and
the topic embeddings are computed once. Warming both at startup is the next slice.

## Phase 1, slice 2: warm up at server start (branch perf/search-startup-warmup, stacked on slice 1)

`warm_matching` (matching_retrieval.py) builds the three Pinecone index handles and the
topic embeddings in the background when the app starts. It never raises, and it is turned
off in tests with `MATCHING_WARMUP_ENABLED=false` (setting `matching_warmup_enabled`).

| First search after a server start (same fake student) | Time |
|---|---|
| Before slice 1 | 66.7 s |
| After slice 1 | 63.7 s |
| After slice 2 (warm-up finished in the background in 19.7 s) | 34.4-37.8 s |

What the remaining 34 s is made of (per step, after warm-up):
- student query embedding (Gemini): 10.7 s, one call, cannot be pre-warmed
- alumni, approved and university Pinecone queries: 1.9 + 2.1 + 1.8 s, run one after another
- per-university chunk lookups: 5 main + 10 topic queries, 8.6 s wall time
- ranking LLM call: 4.5 s

Next candidates: run the three independent Pinecone tier queries together, and find out why
one Gemini embedding call takes about 10 s.
