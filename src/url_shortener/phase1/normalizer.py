"""Backward-compatible Phase 1 re-export of the shared RFC 3986 URL normalizer."""

from url_shortener.common.normalizer import normalize_url

__all__ = ["normalize_url"]
