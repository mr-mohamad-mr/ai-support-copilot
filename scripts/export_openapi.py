"""Write the API's OpenAPI document to docs/api/openapi.json.

The spec is generated from the app itself (code-first), so it is always
what the server serves at /openapi.json. tests/test_openapi_spec.py fails
when the committed file is out of date; regenerate it with:

    python scripts/export_openapi.py          # write docs/api/openapi.json
    python scripts/export_openapi.py --check  # exit 1 if it is stale
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC_PATH = ROOT / "docs" / "api" / "openapi.json"
sys.path.insert(0, str(ROOT))


def render() -> str:
    os.environ.setdefault("COPILOT_ENV", "dev")
    from app.main import app

    return json.dumps(app.openapi(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str]) -> int:
    spec = render()
    if "--check" in argv:
        current = SPEC_PATH.read_text(encoding="utf-8") if SPEC_PATH.exists() else ""
        if current != spec:
            print(f"{SPEC_PATH.relative_to(ROOT)} is out of date; run scripts/export_openapi.py")
            return 1
        print(f"{SPEC_PATH.relative_to(ROOT)} is up to date")
        return 0
    SPEC_PATH.parent.mkdir(parents=True, exist_ok=True)
    SPEC_PATH.write_text(spec, encoding="utf-8")
    print(f"wrote {SPEC_PATH.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
