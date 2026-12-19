"""Retrieval quality on the labelled eval set (tests/eval/eval_set.json).

Runs the real app in-process (TestClient, throwaway database): ingests the
demo documents, asks every question through POST /chat, and reports per
split (dev / test) and per category:

- hit@1: the first citation is the expected document (answerable cases)
- hit@3: the expected document is among the citations (top_k = 3)
- handoff accuracy: unanswerable cases get ``needs_human`` and no citation
- wrong-answer rate: unanswerable cases that were answered anyway

Every rate is printed with its count and a 95% Wilson interval, because a
set this small cannot pin a rate down closely (see docs/evals.md). Every
miss is listed with its score and matched terms for error analysis.

Usage:
    python scripts/eval_retrieval.py            # table + misses
    python scripts/eval_retrieval.py --json     # machine-readable summary
"""

from __future__ import annotations

import json
import math
import os
import sys
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVAL_PATH = ROOT / "tests" / "eval" / "eval_set.json"
sys.path.insert(0, str(ROOT))


def load_eval() -> dict:
    return json.loads(EVAL_PATH.read_text(encoding="utf-8"))


@dataclass
class CaseResult:
    split: str
    category: str
    question: str
    expected: str | None
    titles: list[str]
    needs_human: bool
    top_score: float
    matched_terms: list[str]

    @property
    def answerable(self) -> bool:
        return self.expected is not None

    @property
    def hit1(self) -> bool:
        return bool(self.titles) and self.titles[0] == self.expected

    @property
    def hit3(self) -> bool:
        return self.expected in self.titles

    @property
    def handed_off(self) -> bool:
        return self.needs_human and not self.titles

    @property
    def ok(self) -> bool:
        return self.hit1 if self.answerable else self.handed_off


def run_eval(client, headers: dict, data: dict | None = None) -> list[CaseResult]:
    """Ingest the eval documents for the signed-in tenant and ask every
    question. ``client`` is a TestClient; ``headers`` carry its bearer."""
    data = data or load_eval()
    for title, name in data["documents"].items():
        resp = client.post(
            "/documents",
            headers=headers,
            json={"title": title, "content": (ROOT / "demo-data" / name).read_text()},
        )
        assert resp.status_code == 201, resp.text
    results = []
    for case in data["cases"]:
        resp = client.post("/chat", headers=headers, json={"question": case["question"]})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        results.append(
            CaseResult(
                split=case["split"],
                category=case["category"],
                question=case["question"],
                expected=case["expected_document"],
                titles=[c["document_title"] for c in body["citations"]],
                needs_human=body["needs_human"],
                top_score=body["top_score"],
                matched_terms=body["citations"][0]["matched_terms"] if body["citations"] else [],
            )
        )
    return results


def wilson(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for a proportion (sane at 0 and n)."""
    if n == 0:
        return (0.0, 1.0)
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def rate(successes: int, n: int) -> dict:
    low, high = wilson(successes, n)
    return {
        "successes": successes,
        "n": n,
        "rate": successes / n if n else None,
        "ci95": [round(low, 3), round(high, 3)],
    }


def summarize(results: list[CaseResult]) -> dict:
    """Metrics per split ("all" included) and hit@1/handoff per category."""
    out: dict[str, dict] = {}
    for split in ("dev", "test", "all"):
        rows = [r for r in results if split == "all" or r.split == split]
        ans = [r for r in rows if r.answerable]
        neg = [r for r in rows if not r.answerable]
        out[split] = {
            "hit@1": rate(sum(r.hit1 for r in ans), len(ans)),
            "hit@3": rate(sum(r.hit3 for r in ans), len(ans)),
            "handoff_accuracy": rate(sum(r.handed_off for r in neg), len(neg)),
            "wrong_answer_rate": rate(sum(not r.handed_off for r in neg), len(neg)),
        }
    by_category: dict[str, list[CaseResult]] = defaultdict(list)
    for r in results:
        by_category[r.category].append(r)
    out["by_category"] = {
        cat: rate(sum(r.ok for r in rows), len(rows)) for cat, rows in sorted(by_category.items())
    }
    return out


def _fmt(metric: dict) -> str:
    if not metric["n"]:
        return "n/a"
    low, high = metric["ci95"]
    return (
        f"{metric['successes']}/{metric['n']} ({metric['rate']:.0%}, 95% CI {low:.0%}–{high:.0%})"
    )


def main(argv: list[str]) -> int:
    os.environ["COPILOT_DB_PATH"] = str(Path(tempfile.mkdtemp()) / "eval.db")
    os.environ.setdefault("COPILOT_ENV", "dev")
    os.environ.setdefault("COPILOT_LOG_LEVEL", "WARNING")
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as client:
        creds = {"username": "evaluser", "password": "eval-password"}
        client.post("/auth/register", json={"tenant_name": "Eval", **creds}).raise_for_status()
        token = client.post("/auth/login", json=creds).json()["access_token"]
        results = run_eval(client, {"Authorization": f"Bearer {token}"})
    summary = summarize(results)
    if "--json" in argv:
        print(json.dumps(summary, indent=2))
        return 0
    for r in results:
        mark = "ok  " if r.ok else "MISS"
        got = r.titles or "handoff"
        print(f"{mark} {r.split:4} {r.category:13} {r.top_score:.3f} {r.question} -> {got}")
    print()
    for split in ("dev", "test", "all"):
        s = summary[split]
        print(
            f"{split:4}  hit@1 {_fmt(s['hit@1'])}  hit@3 {_fmt(s['hit@3'])}"
            f"  handoffs {_fmt(s['handoff_accuracy'])}"
        )
    print("\nby category (case passes):")
    for cat, metric in summary["by_category"].items():
        print(f"  {cat:13} {_fmt(metric)}")
    misses = [r for r in results if not r.ok]
    if misses:
        print("\nmisses (for error analysis):")
        for r in misses:
            print(
                f"  [{r.split}/{r.category}] {r.question!r}: expected {r.expected or 'handoff'},"
                f" got {r.titles or 'handoff'} (score {r.top_score:.3f},"
                f" matched {r.matched_terms})"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
