# ADR 0001: SQLite FTS5 candidates + per-tenant BM25 for retrieval

## Status
Accepted (introduced in 0.2.0; replaced the 0.1.0 TF-IDF retriever).

## Date
2026-12-19 (recorded)

## Context
Every `/chat` question has to be matched against one tenant's documents,
and the score has to decide between answering and handing off to a human.
Version 0.1.0 rebuilt a TF-IDF index over the tenant's chunks on every
question: a median of about 350 ms per question on a 4,406-chunk corpus
(`scripts/bench_chat.py`), growing with the corpus.

Constraints: a single small container with SQLite as the only store; no
paid or network services required to run; support questions mostly reuse
the documents' own vocabulary (policy terms, product names, error codes);
a score that means the same across questions, so one threshold works.

## Decision
- Chunks are indexed in an SQLite **FTS5** table maintained by triggers
  (no per-request rebuild). FTS5 returns up to `CANDIDATE_POOL = 50`
  candidates for the caller's tenant, ordered by its `bm25()`.
- Candidates are **re-scored with BM25** (`k1 = 1.2`, `b = 0.75`) using the
  tenant's own statistics (chunk count, average length, document
  frequency) and **normalised to 0..1** by the best score the query could
  reach.
- A chunk below `MIN_SCORE = 0.12`, or below `RELATIVE_FLOOR = 0.4` of the
  best hit, is not an answer. If nothing clears the floor, the response
  has `needs_human = true` and no citations.

## Alternatives considered
- **Keep TF-IDF, cache the index per tenant**: removes the rebuild cost
  but needs invalidation on every upload and delete, and its cosine scores
  were not comparable across questions.
- **FTS5 `bm25()` alone**: fast, but its raw scores depend on corpus size
  and query length and are computed over the whole table (all tenants), so
  a fixed threshold would mean different things per tenant.
- **Embeddings / a vector database**: better on paraphrases, but needs a
  model (a paid API or a local model in the container) and a second store,
  and gives no exact term matches to show in citations. Not ruled out: see
  Consequences.
- **External search (Elasticsearch, Meilisearch)**: another service to run
  for a corpus that fits comfortably in SQLite.

## Consequences
- Median `/chat` retrieval fell to about 17 ms on the same benchmark;
  ingestion is slower because it indexes (about 1.4 s instead of 0.5 s for
  the 3.6 MB corpus).
- Tenant isolation is enforced in the FTS5 query and the re-scoring uses
  only that tenant's statistics, so one tenant's documents never change
  another's scores.
- Lexical retrieval misses paraphrases with no shared words and can match
  an unanswerable question on one generic word. The held-out eval
  ([docs/evals.md](../evals.md)) measures this: 18/22 hit@1 and 5/8
  handoffs. A score threshold cannot separate those cases on this data, so
  the next step is a synonym list or a dense retriever beside BM25,
  judged on new held-out cases.
- `MIN_SCORE` is calibrated on the demo corpus; tenants with very
  different documents may need it tuned.
