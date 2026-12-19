"""The committed OpenAPI document (docs/api/openapi.json) must match the
spec the app generates, so API changes always ship with their contract."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import export_openapi  # noqa: E402


def test_committed_spec_is_up_to_date():
    committed = export_openapi.SPEC_PATH.read_text(encoding="utf-8")
    assert committed == export_openapi.render(), (
        "docs/api/openapi.json is stale: run python scripts/export_openapi.py"
    )


def test_spec_is_openapi_3_1_with_version():
    spec = json.loads(export_openapi.SPEC_PATH.read_text(encoding="utf-8"))
    from app import __version__

    assert spec["openapi"].startswith("3.1")
    assert spec["info"]["version"] == __version__
    # Frontend pages and the metrics endpoint are not part of the API contract.
    assert "/" not in spec["paths"] and "/metrics" not in spec["paths"]


def test_every_error_response_uses_the_envelope():
    spec = json.loads(export_openapi.SPEC_PATH.read_text(encoding="utf-8"))
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            for code, resp in op["responses"].items():
                if code.startswith(("4", "5")):
                    schema = resp["content"]["application/json"]["schema"]
                    assert schema["$ref"].endswith("/ErrorOut"), (
                        method,
                        path,
                        code,
                    )
