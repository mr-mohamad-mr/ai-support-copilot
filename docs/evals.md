# Retrieval eval audit

This is an audit of how `ai-support-copilot` measures answer quality, what
the numbers are, and how far they can be trusted. Re-run it with:

```bash
python scripts/eval_retrieval.py          # per-question table, misses, summary
python scripts/eval_retrieval.py --json   # machine-readable summary
```

`tests/test_eval.py` runs the same code in the test suite and fails when a
floor below is not met.

## What is evaluated

The eval covers the **retrieval and handoff decision** only: for each
question, does `POST /chat` cite the right document first, and does it hand
off to a human when the knowledge base has no answer? Every check is a
binary, code-based pass/fail against a hand-written label in
`tests/eval/eval_set.json`; there is no LLM judge and no similarity score.

**Not evaluated: the optional LLM step.** When `COPILOT_LLM_PROVIDER` is
set, a model rewrites the extractive answer from the retrieved chunks. Its
output is checked at runtime (citations must exist and point at given
sources, every paragraph must cite), and those checks have unit tests,
but there is no eval of the rewritten answers themselves (faithfulness,
whether the cited source supports the sentence, tone). Building one would
need real traces and a validated judge; until then, treat the LLM step as
unmeasured.

## The set

| split | answerable | must hand off | how it was written |
|-------|-----------:|--------------:|--------------------|
| dev   | 18 | 3 | used while tuning retrieval (`MIN_SCORE`, stemming, analyzer) |
| test  | 22 | 8 | written in one pass before their results were seen; never used for tuning |

Each case has a `category`, so failures can be read by type:

- **lexical**: shares words with the answering passage
- **paraphrase**: same need, different words ("money back" for "refund")
- **normalisation**: case or typography differences (all caps, curly apostrophe)
- **off-topic**: nothing to do with the shop
- **near-miss**: shop-related wording, but the documents do not answer it
- **adversarial**: a prompt-injection attempt asked as a question

## Results (measured 2026-12-19, analyzer v2, `MIN_SCORE = 0.12`)

Rates are given with 95% Wilson score intervals: with sets this small the
interval matters more than the point estimate.

| split | hit@1 | hit@3 | handoff accuracy |
|-------|-------|-------|------------------|
| dev   | 18/18 (100%, CI 82–100%) | 18/18 (100%, CI 82–100%) | 3/3 (100%, CI 44–100%) |
| test  | 18/22 (82%, CI 62–93%)   | 18/22 (82%, CI 62–93%)   | 5/8 (62%, CI 31–86%)   |
| all   | 36/40 (90%, CI 77–96%)   | 36/40 (90%, CI 77–96%)   | 8/11 (73%, CI 43–90%)  |

By category (case passes, both splits):

| category | passes |
|----------|--------|
| lexical | 31/31 |
| normalisation | 2/2 |
| off-topic | 3/3 |
| adversarial | 1/1 |
| near-miss | 4/7 |
| paraphrase | 3/7 |

**The dev numbers overstate quality.** The perfect dev score is what the
retrieval was tuned to; the held-out test split is the honest estimate, and
even it is wide: the true test hit@1 could plausibly be anywhere from about
60% to 90%.

## Failure categories (from the 7 test misses)

### 1. Missed paraphrases (4 of 7 paraphrase cases fail)

| question | expected | got |
|----------|----------|-----|
| Can I get my money back if I don't like it? | Returns Policy | handoff (no shared term) |
| Can I swap for another colour? | Returns Policy | handoff (no shared term) |
| I spilled water on my laptop, is that covered? | Warranty and Repairs | handoff (no shared term) |
| My package is missing | Shipping FAQ | Returns Policy (matched only "package") |

Lexical search finds nothing when the customer's words are not in the
document ("money back" vs "refund", "swap" vs "exchange", "spilled water"
vs "liquid damage"). Three of the four fail safe (handoff rather than a
wrong answer); one cites the wrong document. Likely fixes, none applied
yet: a small per-tenant synonym list applied in the analyzer, or adding a
dense/embedding retriever alongside BM25. Either must be judged on the
test split *after* being written, and then new held-out cases added,
because the current test cases would have been seen.

### 2. Single-stray-word false matches (3 of 7 near-miss cases fail)

| question | got | matched terms |
|----------|-----|---------------|
| What are your shop opening hours? | Shipping FAQ | hours, opening |
| Can I pay with Bitcoin? | Warranty and Repairs | pay |
| How do I delete my account? | Account and Billing | account |

An unanswerable question shares one or two generic words with a document
and clears `MIN_SCORE`, so it gets a confident-looking but irrelevant
answer instead of a handoff. These are the worse failure: the customer is
told something wrong instead of being passed to a person.

**Neither simple fix works on this data**, which is why none was applied:

- Raising `MIN_SCORE` cannot separate them: the false matches score 0.141,
  0.221 and 0.258, while correct answers score as low as 0.147 ("Do you
  accept Amex?"), 0.159 and 0.168.
- Requiring two matched terms would remove two of the three false matches
  but also four correct answers that matched one term ("exchange",
  "deliver", "accept", "warranty").

A better signal needs more than the BM25 score (for example term coverage
of the question, or the LLM step's `NO_ANSWER` path, once that is
evaluated).

## Floors in the test suite

`tests/test_eval.py` asserts:

- dev: 18/18 hit@1 and 3/3 handoffs (tuned on, so must stay perfect)
- test: at least 18/22 hit@1, 18/22 hit@3 and 5/8 handoffs

The test floors are the measured values above, not targets. A change that
lowers them is a regression; a change that raises them should raise the
floor in the same commit (and this report).

## Audit findings, by impact

1. **Wrong answers on near-miss questions** (3/8 unanswerable test cases
   answered). Highest impact because the failure is silent. No fix yet;
   see above.
2. **Paraphrases are not retrieved** (4/7). Mostly fail safe as handoffs,
   so the cost is extra human work rather than wrong answers.
3. **The dev split was the only gate before this audit** and it was the
   set the retrieval was tuned on, so the old "18/18" overstated quality.
   Fixed: a held-out split with its own floors.
4. **No confidence intervals before this audit.** Fixed: every rate is
   reported with a Wilson interval.
5. **The LLM step has no eval.** Open; see "What is evaluated".
6. **The set is small and written by one person** (52 cases). Results
   should be re-checked against real customer questions once there are
   traces; real traffic will contain failure types this set does not.
