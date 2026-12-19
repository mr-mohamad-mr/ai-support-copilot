# ADR 0002: Extractive answers by default; an optional LLM step that must pass citation checks

## Status
Accepted (LLM step added in 0.2.0; injection guards added after 1.0.0).

## Date
2026-12-19 (recorded)

## Context
A support answer that is wrong but confident is worse than a handoff.
Customers need to see where an answer came from, and the platform must
work with no model at all (free to run, no data leaving the server).
Generated text, if used, must not be able to invent policies, and both the
retrieved documents and the customer's question are untrusted input that
can carry prompt-injection payloads.

## Decision
- The default answer is **extractive**: the best sentences of each
  retrieved chunk are quoted with `[n]` markers, and each citation points
  at a stored chunk with its exact `char_start`/`char_end`. Nothing in the
  answer comes from outside the retrieved chunks.
- An **optional LLM step** (`COPILOT_LLM_PROVIDER`: `openai`,
  `openai-compatible`, `ollama`; off when unset) may rewrite the answer
  from the retrieved chunks only, through the OpenAI-compatible
  `/chat/completions` API using stdlib `urllib`.
- Its reply is used only if `llm.validate_answer` accepts it: at least one
  citation, every paragraph cites, every `[n]` is a source it was given;
  not `NO_ANSWER`, empty, over-long or non-text; it does not echo the
  prompt's delimiters or rules; it contains no link, e-mail address or
  phone number that is not in the sources. Sources and the question are
  wrapped in their own delimiters with look-alike tags and invisible
  format characters neutralised.
- Any rejection, timeout or provider error falls back to the extractive
  answer. `answer_mode` (`llm`, `extractive`, `handoff`) is returned and
  counted in `/metrics`.

## Alternatives considered
- **LLM-first answers** (generate, then cite): fluent, but every answer
  depends on a model and its output can contain uncited claims.
- **LLM step without validation**: a `[1]` marker would then launder an
  injected phishing link as "cited".
- **A provider SDK**: one more dependency per provider; the
  OpenAI-compatible API covers OpenAI, hosted APIs and free local runtimes
  (Ollama, LM Studio, llama.cpp server, vLLM).

## Consequences
- With no provider configured the system is deterministic and fully
  testable; the eval measures exactly what customers get.
- With a provider, the model can only improve wording; the handoff
  decision is still made by retrieval (ADR 0001).
- The validation checks are structural. They do not verify that a cited
  source actually supports the sentence citing it, and **the LLM step has
  no quality eval** ([docs/evals.md](../evals.md)); faithfulness of
  rewritten answers is unmeasured.
- Extractive answers read as quotes and can be stilted.
