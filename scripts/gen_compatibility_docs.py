#!/usr/bin/env python3
"""Regenerate docs/compatibility.md from the bundled route catalog.

The published page is generated, never hand-edited: run this after any change
to src/aicsbench/compatibility/catalog.yaml. Validation happens in
:func:`aicsbench.compatibility.load`, so a catalog problem fails the run
before the page can drift.

Usage:
    python scripts/gen_compatibility_docs.py [--check]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from aicsbench.compatibility import load  # noqa: E402
from aicsbench.compatibility.render import render_markdown  # noqa: E402

DOCS_FILE = Path(__file__).resolve().parents[1] / "docs" / "compatibility.md"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail if the committed page differs from a fresh render (for CI)",
    )
    args = parser.parse_args(argv)

    page = render_markdown(load())
    if args.check:
        current = DOCS_FILE.read_text() if DOCS_FILE.exists() else None
        if current != page:
            print(
                "docs/compatibility.md is stale; regenerate it with "
                "`python scripts/gen_compatibility_docs.py`",
                file=sys.stderr,
            )
            return 1
        print("docs/compatibility.md is up to date")
        return 0

    DOCS_FILE.write_text(page)
    print(f"wrote {DOCS_FILE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
