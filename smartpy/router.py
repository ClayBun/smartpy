"""SmartPy command-line router.

Primary runtime: Monty Native (Rust).
Fallback runtime: the existing CPython interpreter (unchanged), only when the
configured fallback policy explicitly authorizes it.

The router uses an argument array with execvpe (never a shell), never runs a
script twice, and never retries a Monty runtime error on CPython.
"""
from __future__ import annotations

import os
import sys
import time

from . import (
    ANALYZER_VERSION,
    EXIT_CONFIG,
    EXIT_INCOMPATIBLE,
    EXIT_INTERRUPTED,
    EXIT_NOT_EXECUTABLE,
    EXIT_NOT_FOUND,
    EXIT_OK,
    EXIT_REFUSED,
    EXIT_TIMEOUT,
    EXIT_USAGE,
    SMARTPY_VERSION,
    Any,
    ConfigError,
    UsageError,
    _get_json,
)

HELP_TEXT = """SmartPy - Hybrid Python Runtime Router (Monty Native + CPython)

Usage:
  smartpy [SMARTPY OPTIONS] [--] SCRIPT [ARGS...]
  smartpy [SMARTPY OPTIONS] -c CODE [ARGS...]
  smartpy --check [SMARTPY OPTIONS] SCRIPT|- [ARGS...]
  smartpy --info [--json]
  smartpy --help

Runtime selection:
  (default)                 AUTO: verified Monty subset -> monty-native;
                            otherwise the CPython fallback policy applies
  --runtime monty           Force Monty; report incompatibility instead of switching
  --runtime cpython         Force CPython (explicit user choice; prints a notice)

Options:
  --check                   Analyze compatibility only; never execute the code
  --json                    Machine-readable JSON output for --check / --info
  --allow-cpython-fallback  Authorize automatic CPython fallback for this invocation
  -m, --mount SPEC          Monty-only mount:
                            /host/path::/virtual/path[::ro|rw|overlay[::bytes]]
  --timeout SECONDS         Terminate the runtime and exit 124 after SECONDS
  --no-cache                Bypass the compatibility analysis cache
  --info                    Show resolved paths, versions, policy and cache status
  -h, --help                Show this help
  -V, --version             Show SmartPy version

CPython fallback policy (~/.local/share/smartpy/config.json):
  fallback_policy = ask | allow | deny     (default: ask)
  ask:   automatic fallback only for trusted_paths, interactive confirmation,
         or --allow-cpython-fallback
  deny:  refuse automatic fallback unless --allow-cpython-fallback is given
  allow: allow automatic fallback
  Non-interactive sessions never prompt; an automatic fallback refusal exits 77.
  --runtime cpython is explicit and does not need fallback authorization.
  -m/--mount is Monty-only and is refused whenever CPython would be selected.

Runtime facts used by the router:
  Monty's CLI does not support script arguments or reading a script from stdin ('-').
  Monty has no filesystem access unless -m/--mount is supplied.
  CPython is the original system interpreter; installed packages are preserved.

Exit codes:
  0 success; the selected runtime's own exit code on execution; 1 forced-Monty
  incompatibility; 2 usage/syntax/pre-execution error; 77 CPython fallback refused;
  78 invalid configuration or compatibility database; 124 timeout; 126 runtime not
  executable; 127 runtime not found; 130 interrupted.
"""


class Options:
    def __init__(self) -> None:
        self.runtime = "auto"
        self.check = False
        self.info = False
        self.allow_cpython_fallback = False
        self.mounts: list[str] = []
        self.timeout: float | None = None
        self.json_output = False
        self.no_cache = False
        self.help = False
        self.version = False
        self.code: str | None = None
        self.script: str | None = None
        self.script_args: list[str] = []


def smartpy_home() -> str:
    override = os.environ.get("SMARTPY_HOME")
    if override:
        return os.path.normpath(os.path.expanduser(override))
    return os.path.join(os.path.expanduser("~"), ".local", "share", "smartpy")


def parse_positive_timeout(value: str) -> float:
    try:
        timeout = float(value)
    except ValueError as exc:
        raise UsageError(f"--timeout expects a number, got {value!r}") from exc
    if timeout != timeout or timeout in (float("inf"), float("-inf")) or timeout <= 0:
        raise UsageError("--timeout must be a finite number greater than 0")
    return timeout


def parse_args(argv: list[str]) -> Options:
    opts = Options()
    i = 0
    n = len(argv)

    def next_value(flag: str) -> str:
        nonlocal i
        if i + 1 >= n:
            raise UsageError(f"{flag} requires a value")
        i += 1
        return argv[i]

    while i < n:
        arg = argv[i]
        if arg == "--":
            if i + 1 >= n:
                raise UsageError("missing script after '--'")
            opts.script = argv[i + 1]
            opts.script_args = argv[i + 2 :]
            break
        if arg in ("-h", "--help"):
            opts.help = True
            i += 1
            continue
        if arg in ("-V", "--version"):
            opts.version = True
            i += 1
            continue
        if arg == "--info":
            opts.info = True
            i += 1
            continue
        if arg == "--check":
            opts.check = True
            i += 1
            continue
        if arg == "--allow-cpython-fallback":
            opts.allow_cpython_fallback = True
            i += 1
            continue
        if arg == "--json":
            opts.json_output = True
            i += 1
            continue
        if arg == "--no-cache":
            opts.no_cache = True
            i += 1
            continue
        if arg in ("-m", "--mount"):
            value = next_value(arg)
            if not value:
                raise UsageError(f"{arg} requires a non-empty mount specification")
            opts.mounts.append(value)
            i += 1
            continue
        if arg.startswith("--mount="):
            value = arg.split("=", 1)[1]
            if not value:
                raise UsageError("--mount requires a non-empty mount specification")
            opts.mounts.append(value)
            i += 1
            continue
        if arg == "--runtime":
            value = next_value(arg)
            if value not in ("auto", "monty", "cpython"):
                raise UsageError("--runtime must be one of: auto, monty, cpython")
            opts.runtime = value
            i += 1
            continue
        if arg.startswith("--runtime="):
            value = arg.split("=", 1)[1]
            if value not in ("auto", "monty", "cpython"):
                raise UsageError("--runtime must be one of: auto, monty, cpython")
            opts.runtime = value
            i += 1
            continue
        if arg == "--timeout":
            opts.timeout = parse_positive_timeout(next_value(arg))
            i += 1
            continue
        if arg.startswith("--timeout="):
            opts.timeout = parse_positive_timeout(arg.split("=", 1)[1])
            i += 1
            continue
        if arg == "-c":
            if i + 1 >= n:
                raise UsageError("-c requires a code argument")
            opts.code = argv[i + 1]
            opts.script_args = argv[i + 2 :]
            break
        if arg == "-":
            opts.script = "-"
            opts.script_args = argv[i + 1 :]
            break
        if arg.startswith("-"):
            raise UsageError(f"unknown option: {arg}")
        opts.script = arg
        opts.script_args = argv[i + 1 :]
        break

    if opts.help or opts.version:
        return opts
    if opts.info:
        if opts.check or opts.script is not None or opts.code is not None:
            raise UsageError("--info cannot be combined with --check, a script, or -c")
        if opts.mounts:
            raise UsageError("--info cannot be combined with --mount")
        return opts
    if opts.json_output and not opts.check:
        raise UsageError("--json is only supported with --check or --info")
    if opts.script is None and opts.code is None:
        raise UsageError("missing script or -c CODE (use --help for usage)")
    if opts.runtime == "cpython" and opts.mounts and not opts.check:
        raise UsageError(
            "--mount is Monty-only and cannot be applied to CPython; "
            "refusing to ignore the requested sandbox mounts"
        )
    return opts


def format_reason(reason: dict[str, Any]) -> str:
    line = reason.get("line")
    prefix = f"line {line}: " if line is not None else ""
    return f"{prefix}{reason.get('detail', reason.get('code', 'incompatibility'))}"


def summarize_reasons(result: dict[str, Any], limit: int = 2) -> str:
    parse_error = result.get("parse_error")
    if parse_error:
        line = parse_error.get("line")
        prefix = (
            f"syntax error at line {line}: " if line is not None else "syntax error: "
        )
        return prefix + str(parse_error.get("message", "invalid syntax"))
    reasons = result.get("reasons", [])
    shown = "; ".join(format_reason(r) for r in reasons[:limit])
    if len(reasons) > limit:
        shown += f"; (+{len(reasons) - limit} more)"
    return shown or "compatible with Monty"


def apply_cli_constraints(
    base: dict[str, Any],
    opts: Options,
    is_stdin: bool,
) -> dict[str, Any]:
    result = dict(base)
    reasons = [dict(reason) for reason in base.get("reasons", [])]
    seen = {
        (r.get("code"), r.get("detail"), r.get("line"), r.get("column"))
        for r in reasons
    }

    def add(code: str, detail: str) -> None:
        key = (code, detail, None, None)
        if key in seen:
            return
        seen.add(key)
        reasons.append(
            {"code": code, "detail": detail, "line": None, "column": None}
        )

    if opts.script_args:
        add(
            "monty_cli_arguments_unsupported",
            "Monty's CLI does not accept script or -c arguments; CPython is required to forward them",
        )
    if is_stdin:
        add(
            "monty_cli_stdin_unsupported",
            "Monty's CLI cannot execute a script from standard input ('-'); CPython is required",
        )
    result["reasons"] = reasons
    result["compatible"] = result.get("parse_error") is None and not reasons
    result["recommended_runtime"] = "monty" if result["compatible"] else "cpython"
    return result


def is_trusted_script(script_path: str, cfg: dict[str, Any]) -> bool:
    if not script_path or script_path == "-":
        return False
    real = os.path.realpath(os.path.abspath(script_path))
    for entry in cfg["trusted_paths"]:
        root = os.path.realpath(entry)
        if real == root:
            return True
        try:
            if os.path.isdir(root) and os.path.commonpath([real, root]) == root:
                return True
        except ValueError:
            continue
    return False


def authorize_fallback(
    opts: Options,
    cfg: dict[str, Any],
    result: dict[str, Any],
    script_path: str | None,
) -> tuple[bool, str]:
    if opts.allow_cpython_fallback:
        return True, "explicit --allow-cpython-fallback"
    policy = cfg["fallback_policy"]
    if policy == "allow":
        return True, "fallback_policy=allow"
    if policy == "deny":
        return False, "fallback_policy=deny"
    # policy == "ask"
    if script_path and is_trusted_script(script_path, cfg):
        return True, "trusted_paths match"
    if sys.stdin.isatty() and sys.stderr.isatty():
        summary = summarize_reasons(result)
        sys.stderr.write(
            "[smartpy] CPython fallback requested: "
            + summary
            + "\n[smartpy] Allow CPython fallback for this run? [y/N] "
        )
        sys.stderr.flush()
        try:
            answer = sys.stdin.readline()
        except KeyboardInterrupt:
            return False, "interrupted at confirmation prompt"
        if answer.strip().lower() in ("y", "yes"):
            return True, "interactive confirmation"
        return False, "user declined interactive confirmation"
    return False, "non-interactive session (policy=ask)"


def emit_cpython_notice(
    authorization: str, result: dict[str, Any] | None = None
) -> None:
    if result is not None and not result.get("compatible", True):
        summary = summarize_reasons(result)
        message = (
            f"[smartpy] CPython selected: automatic fallback ({authorization}); "
            f"reason: {summary}\n"
        )
    else:
        message = f"[smartpy] CPython selected: {authorization}\n"
    sys.stderr.write(message)
    sys.stderr.flush()


def emit_refusal(
    opts: Options, cfg: dict[str, Any], result: dict[str, Any], why: str
) -> None:
    policy = cfg["fallback_policy"]
    if why.startswith("user declined") or why.startswith("interrupted"):
        hint = "Run again and confirm, or pass --allow-cpython-fallback."
    elif policy == "deny":
        hint = (
            "trusted_paths does not override deny; pass --allow-cpython-fallback "
            "to authorize this run or change fallback_policy to ask/allow."
        )
    else:
        hint = (
            "Pass --allow-cpython-fallback, add the script to trusted_paths, "
            "or run in an interactive terminal."
        )
    sys.stderr.write(
        "[smartpy] CPython fallback refused: "
        + summarize_reasons(result)
        + f"\n[smartpy] {why}. {hint}\n"
    )
    sys.stderr.flush()


def _close_fd(fd: int | None) -> None:
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass


def _status_to_rc(status: int) -> int:
    rc = os.waitstatus_to_exitcode(status)
    if rc < 0:
        return 128 + (-rc)
    return rc


def _reap_child(pid: int) -> int:
    while True:
        try:
            _wpid, status = os.waitpid(pid, 0)
            return _status_to_rc(status)
        except InterruptedError:
            continue
        except ChildProcessError:
            return 1


def _terminate_child(pid: int) -> None:
    # Signal numbers avoid importing the signal module on the hot path.
    try:
        os.kill(pid, 15)  # SIGTERM
    except OSError:
        pass
    deadline = time.monotonic() + 2.0
    while True:
        try:
            wpid, _status = os.waitpid(pid, os.WNOHANG)
        except InterruptedError:
            continue
        except ChildProcessError:
            return
        if wpid == pid:
            return
        if time.monotonic() >= deadline:
            break
        time.sleep(0.02)
    try:
        os.kill(pid, 9)  # SIGKILL
    except OSError:
        pass
    while True:
        try:
            os.waitpid(pid, 0)
            return
        except InterruptedError:
            continue
        except ChildProcessError:
            return


def _exec_child(cmd: list[str], stdin_fd: int | None, close_fd: int | None) -> None:
    """Child half of run_process: never returns."""
    try:
        if stdin_fd is not None:
            if close_fd is not None:
                os.close(close_fd)
            if stdin_fd != 0:
                os.dup2(stdin_fd, 0)
                os.close(stdin_fd)
        os.execvpe(cmd[0], cmd, os.environ)
    except FileNotFoundError:
        os._exit(127)
    except OSError:
        os._exit(126)
    os._exit(126)


def run_process(
    cmd: list[str],
    timeout: float | None,
    stdin_data: bytes | None,
) -> int:
    sys.stdout.flush()
    sys.stderr.flush()
    exe = cmd[0]
    # Pre-flight check maps launch failures to the documented exit codes
    # without importing subprocess just to launch one process.
    if not os.path.exists(exe):
        sys.stderr.write(f"[smartpy] runtime executable not found: {exe}\n")
        return EXIT_NOT_FOUND
    if os.path.isdir(exe) or not os.access(exe, os.X_OK):
        sys.stderr.write(f"[smartpy] runtime executable is not executable: {exe}\n")
        return EXIT_NOT_EXECUTABLE

    read_fd: int | None = None
    write_fd: int | None = None
    if stdin_data is not None:
        try:
            read_fd, write_fd = os.pipe()
        except OSError as exc:
            sys.stderr.write(f"[smartpy] cannot create stdin pipe: {exc}\n")
            return EXIT_NOT_EXECUTABLE
    try:
        pid = os.fork()
    except OSError as exc:
        _close_fd(read_fd)
        _close_fd(write_fd)
        sys.stderr.write(f"[smartpy] cannot start runtime {exe}: {exc}\n")
        return EXIT_NOT_EXECUTABLE

    if pid == 0:
        _exec_child(cmd, read_fd, write_fd if stdin_data is not None else None)

    # Parent
    if stdin_data is not None:
        _close_fd(read_fd)
        assert write_fd is not None
        os.set_blocking(write_fd, False)

    deadline = None if timeout is None else time.monotonic() + timeout
    timed_out = False
    interrupted = False
    rc: int | None = None
    try:
        if stdin_data is not None:
            view = memoryview(stdin_data)
            offset = 0
            total = len(view)
            while offset < total:
                try:
                    wpid, status = os.waitpid(pid, os.WNOHANG)
                except InterruptedError:
                    continue
                except ChildProcessError:
                    rc = 1
                    break
                if wpid == pid:
                    rc = _status_to_rc(status)
                    break
                if deadline is not None and time.monotonic() >= deadline:
                    timed_out = True
                    break
                try:
                    assert write_fd is not None
                    offset += os.write(write_fd, view[offset : offset + 65536])
                except BlockingIOError:
                    if deadline is not None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            timed_out = True
                            break
                        time.sleep(min(remaining, 0.005))
                    else:
                        time.sleep(0.001)
                except (BrokenPipeError, OSError):
                    break
            _close_fd(write_fd)
            write_fd = None

        if rc is None and not timed_out:
            if deadline is None:
                rc = _reap_child(pid)
            else:
                while True:
                    try:
                        wpid, status = os.waitpid(pid, os.WNOHANG)
                    except InterruptedError:
                        continue
                    except ChildProcessError:
                        rc = 1
                        break
                    if wpid == pid:
                        rc = _status_to_rc(status)
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        break
                    time.sleep(min(remaining, 0.005))
    except KeyboardInterrupt:
        interrupted = True
    finally:
        _close_fd(write_fd)
        if timed_out or interrupted:
            _terminate_child(pid)
            rc = None

    if interrupted:
        sys.stderr.write("[smartpy] interrupted; runtime terminated\n")
        sys.stderr.flush()
        return EXIT_INTERRUPTED
    if timed_out:
        sys.stderr.write(
            f"[smartpy] timeout after {timeout:g}s; runtime terminated\n"
        )
        sys.stderr.flush()
        return EXIT_TIMEOUT
    return rc if rc is not None else 1


def build_command(
    runtime: str,
    cfg: dict[str, Any],
    opts: Options,
) -> list[str]:
    if runtime == "python":
        runtime = "cpython"
    if runtime == "monty":
        cmd = [cfg["monty_path"]]
        for mount in opts.mounts:
            cmd.extend(["-m", mount])
        if opts.code is not None:
            cmd.extend(["-c", opts.code])
        else:
            assert opts.script is not None
            cmd.append(opts.script)
        return cmd
    cmd = [cfg["cpython_path"]]
    if opts.code is not None:
        cmd.extend(["-c", opts.code, *opts.script_args])
    else:
        assert opts.script is not None
        cmd.extend([opts.script, *opts.script_args])
    return cmd


def execute(
    runtime: str,
    cfg: dict[str, Any],
    opts: Options,
    stdin_data: bytes | None,
) -> int:
    if runtime == "cpython" and opts.mounts:
        sys.stderr.write(
            "[smartpy] refusing to run CPython while Monty mounts are specified; "
            "--mount is Monty-only\n"
        )
        return EXIT_USAGE
    cmd = build_command(runtime, cfg, opts)
    return run_process(cmd, timeout=opts.timeout, stdin_data=stdin_data)


def print_incompatibility(result: dict[str, Any], source_label: str) -> None:
    sys.stderr.write(
        f"[smartpy] requested runtime 'monty' cannot run {source_label}: "
        "code is not verified Monty-compatible\n"
    )
    parse_error = result.get("parse_error")
    if parse_error:
        sys.stderr.write("  - " + summarize_reasons(result) + "\n")
        return
    for reason in result.get("reasons", []):
        code = reason.get("code", "incompatibility")
        sys.stderr.write(f"  - {format_reason(reason)} [{code}]\n")


def print_check(
    result: dict[str, Any],
    source_label: str,
    opts: Options,
    db: dict[str, Any],
) -> None:
    if opts.json_output:
        json = _get_json()
        payload = {
            "source": source_label,
            "runtime_requested": opts.runtime,
            "monty_compatible": result["compatible"],
            "recommended_runtime": result["recommended_runtime"],
            "parse_error": result.get("parse_error"),
            "reasons": result.get("reasons", []),
            "requires_mount": result.get("requires_mount", False),
            "has_mount": bool(opts.mounts),
            "cache_hit": result.get("cache_hit", False),
            "compatibility_db": {
                "schema_version": db.get("schema_version"),
                "monty_version": db.get("monty", {}).get("version"),
                "monty_source_commit": db.get("monty", {}).get("source_commit"),
                "sha256": db["_sha256"],
            },
        }
        sys.stdout.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        return

    print(f"source: {source_label}")
    print(f"runtime_requested: {opts.runtime}")
    print(f"monty_compatible: {'yes' if result['compatible'] else 'no'}")
    print(f"recommended_runtime: {result['recommended_runtime']}")
    print(f"requires_mount: {'yes' if result.get('requires_mount') else 'no'}")
    print(f"has_mount: {'yes' if opts.mounts else 'no'}")
    print(f"cache_hit: {'yes' if result.get('cache_hit') else 'no'}")
    if result.get("parse_error"):
        error = result["parse_error"]
        loc = []
        if error.get("line") is not None:
            loc.append(f"line {error['line']}")
        if error.get("column") is not None:
            loc.append(f"column {error['column']}")
        location = f" ({', '.join(loc)})" if loc else ""
        print(f"parse_error{location}: {error.get('message')}")
    reasons = result.get("reasons", [])
    if not reasons:
        print("reasons: none")
    else:
        print("reasons:")
        for reason in reasons:
            print(f"  - {format_reason(reason)} [{reason.get('code')}]")


def _version_of(path: str, args: list[str]) -> str:
    if not os.path.isfile(path):
        return "MISSING"
    if not os.access(path, os.X_OK):
        return "NOT EXECUTABLE"
    try:
        read_fd, write_fd = os.pipe()
    except OSError as exc:
        return f"ERROR: {exc}"
    try:
        pid = os.fork()
    except OSError as exc:
        _close_fd(read_fd)
        _close_fd(write_fd)
        return f"ERROR: {exc}"
    if pid == 0:
        try:
            os.close(read_fd)
            os.dup2(write_fd, 1)
            os.dup2(write_fd, 2)
            if write_fd > 2:
                os.close(write_fd)
            os.execvpe(path, [path, *args], os.environ)
        except OSError:
            os._exit(127)
        os._exit(126)

    os.close(write_fd)
    os.set_blocking(read_fd, False)
    chunks: list[bytes] = []
    deadline = time.monotonic() + 5.0
    timed_out = False
    try:
        while True:
            try:
                chunk = os.read(read_fd, 4096)
                if not chunk:
                    break
                chunks.append(chunk)
                continue
            except BlockingIOError:
                pass
            except OSError:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            time.sleep(min(remaining, 0.002))
    except KeyboardInterrupt:
        timed_out = True
    finally:
        _close_fd(read_fd)
    if timed_out:
        _terminate_child(pid)
        return "TIMEOUT"
    rc = _reap_child(pid)
    output = b"".join(chunks).decode("utf-8", "replace").strip()
    if not output:
        return f"exit {rc}"
    return output.splitlines()[0]


def cmd_info(
    cfg: dict[str, Any],
    home: str,
    db: dict[str, Any],
    as_json: bool,
) -> int:
    cache_dir = os.path.join(home, "cache", "analysis")
    try:
        cache_entries = len([p for p in os.listdir(cache_dir) if p.endswith(".json")])
    except OSError:
        cache_entries = 0
    info = {
        "smartpy_version": SMARTPY_VERSION,
        "analyzer_version": ANALYZER_VERSION,
        "home": home,
        "router": os.path.realpath(__file__),
        "config": cfg["_path"],
        "compatibility_db": db["_path"],
        "compatibility_db_sha256": db["_sha256"],
        "monty_verified_version": db.get("monty", {}).get("version"),
        "monty_source_commit": db.get("monty", {}).get("source_commit"),
        "monty_path": cfg["monty_path"],
        "monty_path_version": _version_of(cfg["monty_path"], ["--version"]),
        "cpython_path": cfg["cpython_path"],
        "cpython_path_version": _version_of(cfg["cpython_path"], ["--version"]),
        "fallback_policy": cfg["fallback_policy"],
        "trusted_paths": cfg["trusted_paths"],
        "cache_enabled": cfg["cache_enabled"],
        "cache_entries": cache_entries,
        "cache_max_entries": cfg["cache_max_entries"],
    }
    if as_json:
        json = _get_json()
        sys.stdout.write(json.dumps(info, indent=2, sort_keys=True) + "\n")
        return EXIT_OK
    print(f"SmartPy {SMARTPY_VERSION} (analyzer v{ANALYZER_VERSION})")
    print(f"home: {info['home']}")
    print(f"router: {info['router']}")
    print(f"config: {info['config']}")
    print(
        f"compatibility_db: {info['compatibility_db']} "
        f"(verified {info['monty_verified_version']}, commit {info['monty_source_commit']})"
    )
    print(f"monty: {info['monty_path']}")
    print(f"monty_version: {info['monty_path_version']}")
    print(f"cpython: {info['cpython_path']}")
    print(f"cpython_version: {info['cpython_path_version']}")
    print(f"fallback_policy: {info['fallback_policy']}")
    print(
        "trusted_paths: "
        + (", ".join(info["trusted_paths"]) if info["trusted_paths"] else "(none)")
    )
    print(
        f"cache: enabled={info['cache_enabled']} entries={info['cache_entries']} "
        f"max_entries={info['cache_max_entries']}"
    )
    return EXIT_OK


def read_script_bytes(script: str) -> bytes:
    try:
        with open(script, "rb") as handle:
            return handle.read()
    except OSError as exc:
        raise UsageError(f"cannot read script {script!r}: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        opts = parse_args(args)
    except UsageError as exc:
        sys.stderr.write(f"smartpy: {exc}\n")
        sys.stderr.write("Try 'smartpy --help' for usage.\n")
        return EXIT_USAGE

    if opts.help:
        sys.stdout.write(HELP_TEXT)
        return EXIT_OK
    if opts.version:
        print(f"smartpy {SMARTPY_VERSION}")
        return EXIT_OK

    # Imported lazily so --help/--version stay fast.
    from .compatibility import load_compatibility, load_config

    home = smartpy_home()
    try:
        cfg = load_config(home)
    except ConfigError as exc:
        sys.stderr.write(f"smartpy: invalid configuration: {exc}\n")
        return EXIT_CONFIG

    if opts.info:
        try:
            db = load_compatibility(home)
        except ConfigError as exc:
            sys.stderr.write(f"smartpy: invalid compatibility database: {exc}\n")
            return EXIT_CONFIG
        return cmd_info(cfg, home, db, opts.json_output)

    # Explicit CPython is a deliberate user choice: no compatibility analysis
    # and no fallback authorization are needed. --check still analyzes below.
    if opts.runtime == "cpython" and not opts.check:
        emit_cpython_notice("explicit --runtime cpython")
        return execute("cpython", cfg, opts, stdin_data=None)

    try:
        db = load_compatibility(home)
    except ConfigError as exc:
        sys.stderr.write(f"smartpy: invalid compatibility database: {exc}\n")
        return EXIT_CONFIG

    from .cache import analyze_with_cache

    is_stdin = opts.code is None and opts.script == "-"
    stdin_data: bytes | None = None
    source_label: str
    filename: str
    try:
        if opts.code is not None:
            source_bytes = opts.code.encode("utf-8")
            filename = "<string>"
            source_label = "<code>"
        elif opts.script == "-":
            source_bytes = sys.stdin.buffer.read()
            stdin_data = source_bytes
            filename = "<stdin>"
            source_label = "<stdin>"
        else:
            assert opts.script is not None
            source_bytes = read_script_bytes(opts.script)
            filename = opts.script
            source_label = opts.script
    except UsageError as exc:
        sys.stderr.write(f"smartpy: {exc}\n")
        return EXIT_USAGE

    base_result = analyze_with_cache(
        home,
        db,
        source_bytes,
        filename,
        has_mount=bool(opts.mounts),
        cfg=cfg,
        no_cache=opts.no_cache,
    )
    result = apply_cli_constraints(base_result, opts, is_stdin=is_stdin)

    if opts.check:
        print_check(result, source_label, opts, db)
        return EXIT_OK

    if opts.runtime == "monty":
        if not result["compatible"]:
            print_incompatibility(result, source_label)
            if result.get("parse_error"):
                return EXIT_USAGE
            return EXIT_INCOMPATIBLE
        return execute("monty", cfg, opts, stdin_data=None)

    # AUTO mode
    if result["compatible"]:
        return execute("monty", cfg, opts, stdin_data=None)

    if opts.mounts:
        sys.stderr.write(
            "[smartpy] CPython fallback refused: the code cannot run on Monty but "
            "-m/--mount is Monty-only; refusing to run unrestricted CPython or "
            "silently ignore mounts\n"
        )
        sys.stderr.write(f"[smartpy] reason: {summarize_reasons(result)}\n")
        return EXIT_USAGE

    allowed, why = authorize_fallback(opts, cfg, result, opts.script)
    if not allowed:
        emit_refusal(opts, cfg, result, why)
        return EXIT_REFUSED

    emit_cpython_notice(why, result)
    run_stdin = stdin_data if is_stdin else None
    return execute("cpython", cfg, opts, stdin_data=run_stdin)
