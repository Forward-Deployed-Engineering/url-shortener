"""Shared domain errors reused across all implementation phases."""


class UrlShortenerError(Exception):
    """Root domain exception for the url-shortener package."""


class InvalidUrlError(UrlShortenerError):
    """Raised when an input URL fails HTTP(S) validation or normalization."""
