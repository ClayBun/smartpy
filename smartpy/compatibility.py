"""Configuration and verified compatibility database loading."""
from __future__ import annotations

import os
import sys

from . import Any, ConfigError, _get_json, _get_sha256


def _normalise_abs_path(value: Any, key: str) -> str:
    if not isinstance(value, str) or value == "":
        raise ConfigError(f"{key} must be a non-empty string")
    if "\x00" in value:
        raise ConfigError(f"{key} contains a NUL byte")
    expanded = os.path.expanduser(value)
    if not os.path.isabs(expanded):
        raise ConfigError(f"{key} must be an absolute path, got {value!r}")
    return os.path.normpath(expanded)


def _which(name: str) -> str | None:
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        if not directory:
            directory = os.curdir
        candidate = os.path.join(directory, name)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return os.path.abspath(candidate)
    return None


def _default_monty_path() -> str:
    found = _which("monty-native")
    if found:
        return found
    return "/data/data/com.termux/files/usr/bin/monty-native"


def _default_cpython_path() -> str:
    if sys.executable and os.path.isabs(sys.executable):
        return os.path.normpath(sys.executable)
    found = _which("python3")
    if found:
        return found
    return "/data/data/com.termux/files/usr/bin/python3"


def load_config(home: str) -> dict[str, Any]:
    """Load and validate ``config.json`` from a SmartPy home directory."""
    json = _get_json()
    path = os.path.join(home, "config.json")
    data: Any = {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        data = {}
    except json.JSONDecodeError as exc:
        raise ConfigError(
            f"invalid JSON in {path}: line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc
    except (OSError, UnicodeError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a JSON object")

    policy = data.get("fallback_policy", "ask")
    if policy not in ("deny", "ask", "allow"):
        raise ConfigError(
            f"fallback_policy must be 'deny', 'ask', or 'allow', got {policy!r}"
        )

    trusted_raw = data.get("trusted_paths", [])
    if not isinstance(trusted_raw, list):
        raise ConfigError("trusted_paths must be a JSON array of absolute paths")
    trusted_paths = [
        _normalise_abs_path(item, f"trusted_paths[{index}]")
        for index, item in enumerate(trusted_raw)
    ]

    monty_path = _normalise_abs_path(
        data.get("monty_path", _default_monty_path()), "monty_path"
    )
    cpython_path = _normalise_abs_path(
        data.get("cpython_path", _default_cpython_path()), "cpython_path"
    )

    cache_enabled = data.get("cache_enabled", True)
    if not isinstance(cache_enabled, bool):
        raise ConfigError("cache_enabled must be true or false")

    cache_max_entries = data.get("cache_max_entries", 256)
    if (
        isinstance(cache_max_entries, bool)
        or not isinstance(cache_max_entries, int)
        or cache_max_entries < 1
        or cache_max_entries > 4096
    ):
        raise ConfigError("cache_max_entries must be an integer between 1 and 4096")

    return {
        "fallback_policy": policy,
        "trusted_paths": trusted_paths,
        "monty_path": monty_path,
        "cpython_path": cpython_path,
        "cache_enabled": cache_enabled,
        "cache_max_entries": cache_max_entries,
        "_path": path,
    }


def resolve_compatibility_path(home: str, explicit: str | None = None) -> str:
    """Resolve the compatibility database path.

    The installed SmartPy home is always authoritative. For ``pip install .``
    deployments that do not run the Termux installer, fall back to the
    setuptools data-file location and then to a source checkout next to the
    package. An explicit ``SMARTPY_HOME`` does not silently fall back.
    """
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    primary = os.path.join(home, "compatibility.json")
    if os.path.isfile(primary):
        return primary
    if os.environ.get("SMARTPY_HOME"):
        return primary
    candidates = [
        os.path.join(sys.prefix, "share", "smartpy", "modules.json"),
        os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "compatibility",
            "modules.json",
        ),
    ]
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    return primary


def load_compatibility(home: str, path: str | None = None) -> dict[str, Any]:
    """Load the verified Monty capability database and verify its checksum."""
    json = _get_json()
    _get_sha256()
    db_path = resolve_compatibility_path(home, path)
    try:
        with open(db_path, "rb") as handle:
            raw = handle.read()
    except OSError as exc:
        raise ConfigError(
            f"cannot read compatibility database {db_path}: {exc}"
        ) from exc
    try:
        db = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"invalid compatibility database {db_path}: {exc}") from exc
    if not isinstance(db, dict) or db.get("schema_version") != 1:
        raise ConfigError(f"unsupported compatibility database schema in {db_path}")

    stored_sha = db.get("content_sha256")
    if stored_sha is not None:
        body = {key: value for key, value in db.items() if key != "content_sha256"}
        expected = _get_sha256()(
            json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        if stored_sha != expected:
            raise ConfigError(
                f"compatibility database integrity check failed for {db_path}; "
                "content_sha256 does not match its contents"
            )

    required_lists = (
        "supported_modules",
        "known_unsupported_modules",
        "unsupported_builtins",
        "dynamic_code_builtins",
    )
    for key in required_lists:
        value = db.get(key)
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            raise ConfigError(f"compatibility database field {key} must be a string array")

    syntax = db.get("syntax")
    if not isinstance(syntax, dict):
        raise ConfigError("compatibility database field syntax must be an object")
    allowed = syntax.get("allowed_ast_nodes")
    rejected = syntax.get("rejected_ast_nodes")
    if not isinstance(allowed, list) or not all(isinstance(x, str) for x in allowed):
        raise ConfigError("syntax.allowed_ast_nodes must be a string array")
    if not isinstance(rejected, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in rejected.items()
    ):
        raise ConfigError("syntax.rejected_ast_nodes must be an object of strings")

    fs = db.get("filesystem_requires_mount")
    if not isinstance(fs, dict):
        raise ConfigError("filesystem_requires_mount must be an object")
    for key in ("modules", "calls"):
        value = fs.get(key)
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            raise ConfigError(f"filesystem_requires_mount.{key} must be a string array")

    for key in ("unsupported_members", "divergent_members"):
        value = db.get(key)
        if not isinstance(value, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in value.items()
        ):
            raise ConfigError(f"{key} must be an object of strings")

    allowed_kwargs = db.get("dataclass_allowed_kwargs", [])
    if not isinstance(allowed_kwargs, list) or not all(
        isinstance(x, str) for x in allowed_kwargs
    ):
        raise ConfigError("dataclass_allowed_kwargs must be a string array")

    # Older schema-1 databases may lack an explicit member allowlist. Treat a
    # missing allowlist as empty so unknown module members stay unsupported.
    allowed_members = db.get("allowed_members", {})
    if not isinstance(allowed_members, dict):
        raise ConfigError("allowed_members must be an object of string arrays")
    normalized_members: dict[str, set[str]] = {}
    for module, members in allowed_members.items():
        if not isinstance(module, str) or not isinstance(members, list) or not all(
            isinstance(member, str) for member in members
        ):
            raise ConfigError(
                "allowed_members must map module names to string arrays"
            )
        normalized_members[module] = set(members)

    db["_path"] = db_path
    db["_sha256"] = _get_sha256()(raw).hexdigest()
    db["_allowed_set"] = set(allowed)
    db["_rejected_map"] = dict(rejected)
    db["_supported_set"] = set(db["supported_modules"])
    db["_supported_by_length"] = sorted(
        db["supported_modules"], key=len, reverse=True
    )
    db["_known_unsupported_set"] = set(db["known_unsupported_modules"])
    db["_unsupported_builtins_set"] = set(db["unsupported_builtins"])
    db["_dynamic_code_set"] = set(db["dynamic_code_builtins"])
    db["_fs_modules"] = set(fs["modules"])
    db["_fs_calls"] = set(fs["calls"])
    db["_dataclass_kwargs"] = set(allowed_kwargs)
    db["_allowed_members"] = normalized_members
    return db
