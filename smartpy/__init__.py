"""SmartPy - conservative hybrid Python runtime router.

Primary runtime: Monty Native (Rust).
Fallback runtime: an existing CPython interpreter, only when the configured
fallback policy explicitly allows it.

The package keeps its top-level imports tiny so the ``--help``/``--version``
paths and the explicit-CPython path avoid importing the AST parser, JSON
encoder/decoder, or hashlib wrappers.
"""

from __future__ import annotations

SMARTPY_VERSION = "1.0.0"
ANALYZER_VERSION = "1"
CACHE_SCHEMA_VERSION = 1

EXIT_OK = 0
EXIT_INCOMPATIBLE = 1
EXIT_USAGE = 2
EXIT_REFUSED = 77
EXIT_CONFIG = 78
EXIT_TIMEOUT = 124
EXIT_NOT_EXECUTABLE = 126
EXIT_NOT_FOUND = 127
EXIT_INTERRUPTED = 130

# ``Any`` is kept as an alias so postponed annotations in the other modules do
# not require importing typing during startup.
Any = object

ast = None
json = None
_sha256 = None


def _get_ast():
    """Import and cache the standard-library ``ast`` module on first use."""
    global ast
    if ast is None:
        import ast as _ast_module

        ast = _ast_module
    return ast


def _get_json():
    """Import and cache the standard-library ``json`` module on first use."""
    global json
    if json is None:
        import json as _json_module

        json = _json_module
    return json


def _get_sha256():
    """Return a SHA-256 constructor, preferring the C extension behind hashlib."""
    global _sha256
    if _sha256 is None:
        try:
            # The C extension used by hashlib avoids importing hashlib's
            # additional wrappers on every SmartPy startup.
            from _hashlib import openssl_sha256 as _openssl_sha256

            _sha256 = _openssl_sha256
        except ImportError:  # pragma: no cover - builds without OpenSSL
            import hashlib as _hashlib_fallback

            _sha256 = _hashlib_fallback.sha256
    return _sha256


class UsageError(Exception):
    """Invalid SmartPy command line."""


class ConfigError(Exception):
    """Invalid SmartPy configuration or compatibility database."""
