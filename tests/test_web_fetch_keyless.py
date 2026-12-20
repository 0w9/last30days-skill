"""Tests for scripts/lib/web_fetch_keyless.py — keyless URL-to-markdown fetch."""

from unittest import mock

import pytest

from lib import http, web_fetch_keyless


class TestFetchMarkdown:
    """fetch_markdown turns a URL into clean markdown via the keyless reader."""

    def test_happy_path(self):
        body = "Title: Example\nURL Source: https://example.com\n\n# Example\n\nReal content."
        with mock.patch.object(web_fetch_keyless.http, "get_text", return_value=body) as gt:
            result = web_fetch_keyless.fetch_markdown("https://example.com")
        assert result.ok is True
        assert result.provider == "jina"
        assert "Real content." in result.markdown
        assert result.cached_snapshot is False
        # Requests the reader-prefixed URL with a text accept header.
        called_url = gt.call_args.args[0]
        assert called_url == "https://r.jina.ai/https://example.com"
        assert gt.call_args.kwargs.get("accept") == "text/plain"

    def test_cached_snapshot_flagged(self):
        body = "Warning: showing a cached snapshot of this page.\n\n# Title\n\nbody"
        with mock.patch.object(web_fetch_keyless.http, "get_text", return_value=body):
            result = web_fetch_keyless.fetch_markdown("https://example.com/post")
        assert result.ok is True
        assert result.cached_snapshot is True

    @pytest.mark.parametrize(
        "post_kwargs",
        [
            {"side_effect": http.HTTPError("503 unavailable")},
            {"return_value": {"markdown": {"success": False, "data": "ignored"}}},
        ],
    )
    def test_fetch_failure_returns_typed_empty(self, post_kwargs):
        with (
            mock.patch.object(web_fetch_keyless.http, "get_text", return_value=None),
            mock.patch.object(web_fetch_keyless.http, "post", **post_kwargs),
        ):
            result = web_fetch_keyless.fetch_markdown("https://example.com")
        assert result.ok is False
        assert result.markdown == ""
        assert result.reason == "fetch-failed"

    def test_empty_body_returns_typed_empty(self):
        with (
            mock.patch.object(web_fetch_keyless.http, "get_text", return_value="   \n  "),
            mock.patch.object(
                web_fetch_keyless.http, "post", return_value={"markdown": {"success": True, "data": "   "}}
            ),
        ):
            result = web_fetch_keyless.fetch_markdown("https://example.com")
        assert result.ok is False
        assert result.reason == "empty-body"

    def test_invalid_url_makes_no_request(self):
        with mock.patch.object(web_fetch_keyless.http, "get_text") as gt:
            result = web_fetch_keyless.fetch_markdown("not a url")
        assert result.ok is False
        assert result.reason == "invalid-url"
        gt.assert_not_called()

    def test_empty_url_makes_no_request(self):
        with mock.patch.object(web_fetch_keyless.http, "get_text") as gt:
            result = web_fetch_keyless.fetch_markdown("")
        assert result.ok is False
        assert result.reason == "invalid-url"
        gt.assert_not_called()

    def test_fallback_to_context_dev_keyless_on_jina_failure(self, monkeypatch):
        monkeypatch.delenv("CONTEXT_DEV_API_KEY", raising=False)
        resp = {"markdown": {"success": True, "data": "# Example\n\nFallback."}, "cache_metadata": {"status": "miss"}}
        with (
            mock.patch.object(web_fetch_keyless.http, "get_text", return_value=None),
            mock.patch.object(web_fetch_keyless.http, "post", return_value=resp) as post,
        ):
            result = web_fetch_keyless.fetch_markdown("https://example.com")
        assert result.ok is True
        assert result.provider == "context-dev"
        assert "Fallback." in result.markdown
        assert result.cached_snapshot is False
        assert post.call_args.args[0] == web_fetch_keyless.CONTEXT_DEV_SCRAPE_URL
        assert post.call_args.kwargs["json_data"] == {"url": "https://example.com", "formats": {"markdown": True}}
        assert "Authorization" not in post.call_args.kwargs["headers"]
        assert post.call_args.kwargs["public_only"] is True
        assert post.call_args.kwargs["max_bytes"] == 4 * 1024 * 1024
        assert post.call_args.kwargs["decode_errors"] == "replace"
        guard = post.call_args.kwargs["redirect_guard"]
        assert guard("https://api.context.dev/v1/web/scrape") is True
        assert guard("http://api.context.dev/v1/web/scrape") is False
        assert guard("https://evil.example/v1/web/scrape") is False
        assert guard("http://169.254.169.254/latest/meta-data/") is False

    def test_fallback_to_context_dev_forwards_optional_api_key_and_cache_hit(self, monkeypatch):
        monkeypatch.setenv("CONTEXT_DEV_API_KEY", "ctx_test_dummy_key")
        resp = {"markdown": {"success": True, "data": "# Cached\n\nBody."}, "cache_metadata": {"status": "hit"}}
        with (
            mock.patch.object(web_fetch_keyless.http, "get_text", return_value=""),
            mock.patch.object(web_fetch_keyless.http, "post", return_value=resp) as post,
        ):
            result = web_fetch_keyless.fetch_markdown("https://example.com/article")
        assert result.ok is True
        assert result.provider == "context-dev"
        assert result.cached_snapshot is True
        assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer ctx_test_dummy_key"
