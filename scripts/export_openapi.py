#!/usr/bin/env python3
"""Export or verify the committed OpenAPI 3 schema (openapi/schema.yaml)."""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT / "openapi" / "schema.yaml"
VERSION_PATH = ROOT / "openapi" / "schema-version.txt"


def render_schema() -> bytes:
    env = os.environ.copy()
    env.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.test")
    with tempfile.NamedTemporaryFile(suffix=".yaml", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "manage.py"),
                "spectacular",
                "--validate",
                "--fail-on-warn",
                "--file",
                str(tmp_path),
            ],
            check=True,
            env=env,
            cwd=str(ROOT),
        )
        return tmp_path.read_bytes()
    finally:
        tmp_path.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="Fail if committed schema is stale.")
    args = parser.parse_args()

    rendered = render_schema()
    digest = hashlib.sha256(rendered).hexdigest()

    if args.check:
        if not SCHEMA_PATH.exists() or SCHEMA_PATH.read_bytes() != rendered:
            print("ERROR: openapi/schema.yaml is out of date. Run: python scripts/export_openapi.py")
            return 1
        if not VERSION_PATH.exists() or VERSION_PATH.read_text().strip() != digest:
            print("ERROR: openapi/schema-version.txt is out of date. Run: python scripts/export_openapi.py")
            return 1
        print(f"OK: OpenAPI schema matches ({digest[:12]})")
        return 0

    SCHEMA_PATH.parent.mkdir(parents=True, exist_ok=True)
    SCHEMA_PATH.write_bytes(rendered)
    VERSION_PATH.write_text(f"{digest}\n")
    print(f"Wrote {SCHEMA_PATH} (sha256={digest[:12]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
