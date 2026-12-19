"""Retrieval quality gate on the labelled eval set (tests/eval/), run end to
end through POST /chat by scripts/eval_retrieval.py.

The set has two splits. ``dev`` cases are the ones the retrieval was tuned
on, so they must stay perfect. ``test`` cases are held out (paraphrases,
near-miss off-topic questions, normalisation, an injection attempt) and
their floors are the honestly measured values, not targets: a change that
lowers them is a regression, a change that raises them should raise the
floor too. See docs/evals.md for the audit behind these numbers."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "eval_retrieval", ROOT / "scripts" / "eval_retrieval.py"
)
eval_retrieval = importlib.util.module_from_spec(_spec)
sys.modules["eval_retrieval"] = eval_retrieval  # dataclasses resolve their module
_spec.loader.exec_module(eval_retrieval)

EVAL = eval_retrieval.load_eval()

# dev split: tuned on, must stay perfect.
DEV_MIN_HIT1 = 18  # of 18 answerable
DEV_MIN_HANDOFFS = 3  # of 3 off-topic
# test split: held out, floors = measured on 2026-12-19 (docs/evals.md).
TEST_MIN_HIT1 = 18  # of 22 answerable
TEST_MIN_HIT3 = 18  # of 22 answerable
TEST_MIN_HANDOFFS = 5  # of 8 unanswerable


def test_eval_set_is_well_formed():
    cases = EVAL["cases"]
    assert {c["split"] for c in cases} == {"dev", "test"}
    for case in cases:
        assert case["category"]
        if case["expected_document"] is not None:
            assert case["expected_document"] in EVAL["documents"]
    questions = [c["question"].casefold() for c in cases]
    assert len(questions) == len(set(questions)), "duplicate question in eval set"
    test_cases = [c for c in cases if c["split"] == "test"]
    assert len(test_cases) >= 30


def test_wilson_interval_bounds():
    assert eval_retrieval.wilson(0, 0) == (0.0, 1.0)
    low, high = eval_retrieval.wilson(18, 18)
    assert high == 1.0 and 0.8 < low < 0.85
    low, high = eval_retrieval.wilson(0, 5)
    assert low == 0.0 and high < 0.5


def test_eval_meets_floors(client, alice):
    results = eval_retrieval.run_eval(client, alice, EVAL)
    summary = eval_retrieval.summarize(results)
    misses = [(r.split, r.question) for r in results if not r.ok]
    dev, test = summary["dev"], summary["test"]
    assert dev["hit@1"]["n"] == 18 and dev["handoff_accuracy"]["n"] == 3
    assert dev["hit@1"]["successes"] >= DEV_MIN_HIT1, misses
    assert dev["handoff_accuracy"]["successes"] >= DEV_MIN_HANDOFFS, misses
    assert test["hit@1"]["n"] == 22 and test["handoff_accuracy"]["n"] == 8
    assert test["hit@1"]["successes"] >= TEST_MIN_HIT1, misses
    assert test["hit@3"]["successes"] >= TEST_MIN_HIT3, misses
    assert test["handoff_accuracy"]["successes"] >= TEST_MIN_HANDOFFS, misses
