#!/usr/bin/env python3
"""Runnable example: fetch a URL as markdown via Jina Reader with Context.dev fallback.

Usage:
    uv run python examples/context_dev_keyless_fallback.py [https://example.com]
"""

from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "last30days" / "scripts"))
from lib import web_fetch_keyless  # noqa: E402


def main() -> int:
    url = sys.argv[1] if len(sys.argv) > 1 else "https://example.com"
    result = web_fetch_keyless.fetch_markdown(url, timeout=20, retries=1)
    if not result.ok:
        print(f"Fetch failed: {result.reason}", file=sys.stderr)
        return 1
    print(f"Provider: {result.provider} | Cached: {result.cached_snapshot}\n{result.markdown[:1000]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
