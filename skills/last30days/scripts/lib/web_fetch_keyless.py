"""Keyless URL-to-markdown fetch (floor tier for engine-side page reads).

Turns any URL into clean, JS-rendered markdown via Jina Reader's free hosted
endpoint (``https://r.jina.ai/{url}``) with no API key, falling back to
Context.dev (``https://api.context.dev/v1/web/scrape``; keyless or optional
``CONTEXT_DEV_API_KEY``) when Jina fails or returns an empty body. This is a
*fallback* tier, never the primary firehose:

- On agent hosts with a native fetch tool, prefer that (this module exists for
  headless/cron and hosts without one).
- Free tiers are rate-limited and may return cached snapshots (staleness), so
  callers should treat results as best-effort and record when it was used.
- The target URL is sent to a third party; only use for public-research fetches.

Never raises. Returns a typed :class:`KeylessFetchResult` carrying the failure
reason on any error, so tiered callers (and the source-health layer) can fall
through or report degradation instead of seeing a bare empty string.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
import re
from typing import Optional
from urllib.parse import urlsplit

from . import http, public_host

JINA_READER_PREFIX = "https://r.jina.ai/"
CONTEXT_DEV_SCRAPE_URL = "https://api.context.dev/v1/web/scrape"
_RESERVED_HOST_SUFFIXES = frozenset({"localhost", "local", "internal", "localdomain", "arpa"})
_VALID_DOMAIN_RE = re.compile(
    r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+"
)
_VALID_TLD_RE = re.compile(r"[a-z]{2,63}|xn--[a-z0-9-]{2,59}")

DEFAULT_FETCH_TIMEOUT = 30
_MAX_MARKDOWN_BYTES = 4 * 1024 * 1024


@dataclass
class KeylessFetchResult:
    """Result of a keyless page fetch.

    ``ok`` is True only when markdown was retrieved. On failure, ``markdown`` is
    empty and ``reason`` explains why (consumed by the source-health layer).
    """

    url: str
    ok: bool
    markdown: str = ""
    reason: str = ""
    cached_snapshot: bool = False
    provider: str = ""


def _looks_like_http_url(url: str) -> bool:
    if not isinstance(url, str) or not url or "\\" in url:
        return False
    if not public_host.is_public_address_syntax(url):
        return False
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return False
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    # Reject percent-escapes, non-ASCII, and backslashes in authority to avoid
    # RFC-3986 vs WHATWG URL parser differentials at Jina Reader.
    if not parsed.netloc.isascii() or "%" in parsed.netloc or "\\" in parsed.netloc:
        return False
    if port is not None and not (
        (scheme == "https" and port == 443) or (scheme == "http" and port == 80)
    ):
        return False
    host = (parsed.hostname or "").rstrip(".").lower()
    if not host or not host.isascii() or not _VALID_DOMAIN_RE.fullmatch(host):
        return False
    if public_host._parse_ip_literal(host) is not None:
        return False
    labels = host.split(".")
    if host == "localhost" or labels[-1] in _RESERVED_HOST_SUFFIXES:
        return False
    if not _VALID_TLD_RE.fullmatch(labels[-1]):
        return False
    return True


def _https_host_redirect_guard(
    target: str,
    allowed_host: str,
    allow_subdomains: bool = False,
) -> bool:
    if not isinstance(target, str) or not target or "\\" in target:
        return False
    if not public_host.is_public_address_syntax(target):
        return False
    try:
        parsed = urlsplit(target)
        port = parsed.port
    except ValueError:
        return False
    if not parsed.netloc.isascii() or "%" in parsed.netloc or "\\" in parsed.netloc:
        return False
    if port is not None and port != 443:
        return False
    host = (parsed.hostname or "").rstrip(".").lower()
    if parsed.scheme.lower() != "https":
        return False
    if host == allowed_host:
        return True
    return allow_subdomains and host.endswith(f".{allowed_host}")


def _reader_redirect_guard(target: str) -> bool:
    return _https_host_redirect_guard(target, "r.jina.ai", allow_subdomains=True)


def _context_dev_redirect_guard(target: str) -> bool:
    return _https_host_redirect_guard(target, "api.context.dev", allow_subdomains=False)


def _detect_cached_snapshot(markdown: str) -> bool:
    """Best-effort detection of Jina's cached-snapshot warning.

    Jina prepends a small metadata/warning header to the text response; when it
    serves a cached copy it says so. We scan only the leading window to avoid
    false positives from article bodies that happen to mention caching.
    """
    head = markdown[:600].lower()
    return "cached" in head and "snapshot" in head


def _fetch_via_context_dev(
    url: str,
    timeout: int = DEFAULT_FETCH_TIMEOUT,
    retries: int = 2,
) -> Optional[KeylessFetchResult]:
    """Fallback fetch via Context.dev /v1/web/scrape (keyless or optional API key)."""
    headers = {"Accept": "application/json"}
    api_key = os.environ.get("CONTEXT_DEV_API_KEY", "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    try:
        payload = http.post(
            CONTEXT_DEV_SCRAPE_URL,
            json_data={"url": url, "formats": {"markdown": True}},
            headers=headers,
            timeout=timeout,
            retries=retries,
            public_only=True,
            redirect_guard=_context_dev_redirect_guard,
            max_bytes=_MAX_MARKDOWN_BYTES,
            decode_errors="replace",
        )
    except (http.HTTPError, ValueError, TypeError, OSError):
        return None

    md = payload.get("markdown") if isinstance(payload, dict) else None
    if isinstance(md, dict):
        md = md.get("data") if md.get("success") is not False else None
    if not isinstance(md, str) or not md.strip():
        return None

    cache_meta = payload.get("cache_metadata") if isinstance(payload, dict) else None
    cached_snapshot = isinstance(cache_meta, dict) and cache_meta.get("status") == "hit"
    return KeylessFetchResult(
        url=url,
        ok=True,
        markdown=md,
        cached_snapshot=cached_snapshot,
        provider="context-dev",
    )


def fetch_markdown(
    url: str,
    timeout: int = DEFAULT_FETCH_TIMEOUT,
    retries: int = 2,
) -> KeylessFetchResult:
    """Fetch ``url`` as clean markdown via Jina Reader with Context.dev fallback.

    Args:
        url: The http(s) URL to fetch.
        timeout: Per-attempt HTTP timeout in seconds.
        retries: Retry budget (kept low; this is a fail-fast floor tier).

    Returns:
        A :class:`KeylessFetchResult`. ``ok`` is False with a populated
        ``reason`` on invalid input, network failure, or empty body.
    """
    if not url or not _looks_like_http_url(url):
        return KeylessFetchResult(url=url or "", ok=False, reason="invalid-url")

    reader_url = f"{JINA_READER_PREFIX}{url}"
    try:
        text = http.get_text(
            reader_url,
            timeout=timeout,
            retries=retries,
            accept="text/plain",
            public_only=True,
            redirect_guard=_reader_redirect_guard,
            max_bytes=_MAX_MARKDOWN_BYTES,
            decode_errors="replace",
        )
    except UnicodeDecodeError:
        return KeylessFetchResult(url=url, ok=False, reason="decode-error")

    if text is not None and text.strip():
        return KeylessFetchResult(
            url=url,
            ok=True,
            markdown=text,
            cached_snapshot=_detect_cached_snapshot(text),
            provider="jina",
        )

    primary_reason = "fetch-failed" if text is None else "empty-body"
    fallback = _fetch_via_context_dev(url, timeout=timeout, retries=retries)
    if fallback is not None:
        return fallback

    return KeylessFetchResult(url=url, ok=False, reason=primary_reason)
