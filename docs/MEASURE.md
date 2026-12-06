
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
