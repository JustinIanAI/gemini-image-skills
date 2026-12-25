#!/usr/bin/env python3
"""Rebuild data/example-cases.json from style-library.json and cases.json (stdlib only)."""

from __future__ import annotations

import argparse
import importlib
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from _shared import catalog as _catalog
else:
    _skills_dir = str(Path(__file__).resolve().parents[1] / "skills")
    if _skills_dir not in sys.path:
        sys.path.insert(0, _skills_dir)
    _catalog = importlib.import_module("_shared.catalog")

DEFAULT_REPO = _catalog.DEFAULT_REPO
build_example_cases_data = _catalog.build_example_cases_data
write_example_cases_index = _catalog.write_example_cases_index


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Regenerate data/example-cases.json for referenced template exampleCases."
    )
    parser.add_argument(
        "--repo",
        default=str(DEFAULT_REPO),
        help="Path to data directory containing style-library.json and cases.json",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify example-cases.json is up to date without writing it",
    )
    args = parser.parse_args()
    repo = Path(args.repo).expanduser().resolve()

    if args.check:
        expected = build_example_cases_data(repo)
        index_path = repo / "example-cases.json"
        if not index_path.is_file():
            print(f"Missing {index_path}", file=sys.stderr)
            return 1
        actual = json.loads(index_path.read_text(encoding="utf-8"))
        if actual != expected:
            print(f"Out-of-date {index_path}; run scripts/build_example_cases.py", file=sys.stderr)
            return 1
        print(f"OK: {index_path} ({expected['totalCases']} cases)")
        return 0

    out_path = write_example_cases_index(repo)
    size_bytes = out_path.stat().st_size
    data = json.loads(out_path.read_text(encoding="utf-8"))
    print(f"Wrote {out_path} ({data['totalCases']} cases, {size_bytes} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
