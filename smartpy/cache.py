"""Analysis-only compatibility cache with atomic writes and strict validation."""
from __future__ import annotations

import os

from . import (
    ANALYZER_VERSION,
    CACHE_SCHEMA_VERSION,
    Any,
    _get_json,
    _get_sha256,
)


def cache_key(source_bytes: bytes, db: dict[str, Any], has_mount: bool) -> str:
    digest = _get_sha256()()
    digest.update(f"smartpy-analysis-v{ANALYZER_VERSION}|".encode("ascii"))
    digest.update(db["_sha256"].encode("ascii"))
    digest.update(b"|mount=" + ("1" if has_mount else "0").encode("ascii") + b"|")
    digest.update(source_bytes)
    return digest.hexdigest()


_RESULT_FIELDS = frozenset(
    {
        "schema_version",
        "analyzer_version",
        "compatibility_db_sha256",
        "monty_version",
        "monty_source_commit",
        "cache_hit",
        "parse_error",
        "compatible",
        "recommended_runtime",
        "requires_mount",
        "reasons",
    }
)
_CACHE_FIELDS = frozenset(
    {
        "cache_schema_version",
        "cache_key",
        "analyzer_version",
        "cache_payload_sha256",
        "result",
    }
)


def _payload_sha256(payload: dict[str, Any]) -> str:
    json = _get_json()
    body = {key: value for key, value in payload.items() if key != "cache_payload_sha256"}
    return _get_sha256()(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _valid_cached_result(result: Any, db: dict[str, Any]) -> bool:
    """Validate the cached analysis payload before trusting it for routing."""
    if not isinstance(result, dict):
        return False
    if set(result) != _RESULT_FIELDS:
        return False
    if result.get("schema_version") != 1:
        return False
    if result.get("analyzer_version") != ANALYZER_VERSION:
        return False
    if result.get("compatibility_db_sha256") != db["_sha256"]:
        return False
    if result.get("monty_version") != db.get("monty", {}).get("version"):
        return False
    if result.get("monty_source_commit") != db.get("monty", {}).get("source_commit"):
        return False
    if result.get("cache_hit") is not False:
        return False
    parse_error = result.get("parse_error")
    if parse_error is not None:
        if not isinstance(parse_error, dict):
            return False
        if not isinstance(parse_error.get("message"), str):
            return False
        for field in ("line", "column"):
            value = parse_error.get(field)
            if value is not None and not isinstance(value, int):
                return False
    reasons = result.get("reasons")
    if not isinstance(reasons, list):
        return False
    for reason in reasons:
        if not isinstance(reason, dict):
            return False
        if not isinstance(reason.get("code"), str) or not isinstance(
            reason.get("detail"), str
        ):
            return False
        for field in ("line", "column"):
            value = reason.get(field)
            if value is not None and not isinstance(value, int):
                return False
    compatible = result.get("compatible")
    if not isinstance(compatible, bool):
        return False
    if compatible != (parse_error is None and not reasons):
        return False
    expected_runtime = "monty" if compatible else "cpython"
    if result.get("recommended_runtime") != expected_runtime:
        return False
    if not isinstance(result.get("requires_mount"), bool):
        return False
    return True


def read_cache(
    cache_dir: str, key: str, db: dict[str, Any]
) -> dict[str, Any] | None:
    json = _get_json()
    path = os.path.join(cache_dir, key + ".json")
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
        cached = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if (
        not isinstance(cached, dict)
        or set(cached) != _CACHE_FIELDS
        or cached.get("cache_schema_version") != CACHE_SCHEMA_VERSION
        or cached.get("cache_key") != key
        or cached.get("analyzer_version") != ANALYZER_VERSION
    ):
        return None
    checksum = cached.get("cache_payload_sha256")
    if not isinstance(checksum, str) or checksum != _payload_sha256(cached):
        return None
    result = cached.get("result")
    if not _valid_cached_result(result, db):
        return None
    assert isinstance(result, dict)
    validated = dict(result)
    validated["cache_hit"] = True
    return validated


def prune_cache(cache_dir: str, max_entries: int) -> None:
    try:
        entries = [
            name
            for name in os.listdir(cache_dir)
            if name.endswith(".json") and not name.startswith(".tmp-")
        ]
    except OSError:
        return
    if len(entries) <= max_entries:
        return
    dated: list[tuple[float, str]] = []
    for name in entries:
        entry = os.path.join(cache_dir, name)
        try:
            dated.append((os.stat(entry).st_mtime, entry))
        except OSError:
            continue
    dated.sort()
    for _, entry in dated[: max(0, len(dated) - max_entries)]:
        try:
            os.unlink(entry)
        except OSError:
            pass


def write_cache(
    cache_dir: str,
    key: str,
    result: dict[str, Any],
    max_entries: int,
) -> None:
    json = _get_json()
    try:
        os.makedirs(cache_dir, exist_ok=True)
        payload: dict[str, Any] = {
            "cache_schema_version": CACHE_SCHEMA_VERSION,
            "cache_key": key,
            "analyzer_version": ANALYZER_VERSION,
            "result": result,
        }
        payload["cache_payload_sha256"] = _payload_sha256(payload)
        data = (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")
        temp_name = os.path.join(
            cache_dir, f".tmp-{os.getpid()}-{os.urandom(8).hex()}"
        )
        fd = os.open(temp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(temp_name, os.path.join(cache_dir, key + ".json"))
        except BaseException:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
        prune_cache(cache_dir, max_entries)
    except OSError:
        # Cache failures must never prevent execution.
        pass


def analyze_with_cache(
    home: str,
    db: dict[str, Any],
    source_bytes: bytes,
    filename: str,
    has_mount: bool,
    cfg: dict[str, Any],
    no_cache: bool,
) -> dict[str, Any]:
    key = cache_key(source_bytes, db, has_mount)
    cache_dir = os.path.join(home, "cache", "analysis")
    use_cache = bool(cfg["cache_enabled"]) and not no_cache
    if use_cache:
        cached = read_cache(cache_dir, key, db)
        if cached is not None:
            return cached
    # Import the AST analyzer only on a cache miss.
    from .analyzer import analyze_source

    result = analyze_source(source_bytes, filename, db, has_mount)
    if use_cache:
        write_cache(cache_dir, key, result, cfg["cache_max_entries"])
    return result
