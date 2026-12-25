"""Shared test helpers for the SmartPy test suite (standard library only)."""

from __future__ import annotations

import json
import os
import pty
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPAT_DB = REPO_ROOT / "compatibility" / "modules.json"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
REAL_PYTHON = sys.executable
TERMUX = os.path.isdir("/data/data/com.termux/files/usr")

CPYTHON_NOTICE = "[smartpy] CPython selected"

_DB = json.loads(COMPAT_DB.read_text(encoding="utf-8"))
MONTY_EXPECTED_VERSION = _DB["monty"]["version"]


def _find_monty() -> str | None:
    candidate = os.environ.get("SMARTPY_TEST_MONTY") or shutil.which("monty-native")
    if not candidate:
        termux_default = "/data/data/com.termux/files/usr/bin/monty-native"
        if os.path.exists(termux_default):
            candidate = termux_default
    if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
        try:
            proc = subprocess.run(
                [candidate, "--version"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode == 0 and proc.stdout.strip() == MONTY_EXPECTED_VERSION:
            return os.path.abspath(candidate)
    return None


REAL_MONTY = _find_monty()
MONTY_AVAILABLE = REAL_MONTY is not None
require_monty = unittest.skipUnless(
    MONTY_AVAILABLE, f"{MONTY_EXPECTED_VERSION} native binary not available"
)

# Tests normally exercise the source checkout with ``python -m smartpy``.
# Set SMARTPY_BIN to run the suite against an installed launcher.
SMARTPY_BIN = os.environ.get("SMARTPY_BIN")
if SMARTPY_BIN:
    SMARTPY_COMMAND = [SMARTPY_BIN]
else:
    SMARTPY_COMMAND = [sys.executable, "-m", "smartpy"]


def python_at_least(major: int, minor: int) -> bool:
    return (sys.version_info.major, sys.version_info.minor) >= (major, minor)


def parseable_as_python(source: str) -> bool:
    try:
        compile(source, "<smartpy-test>", "exec")
    except SyntaxError:
        return False
    return True


class SmartPyBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="smartpy-test-"))
        self._home_counter = 0
        self.command = list(SMARTPY_COMMAND)
        self.default_home = self.make_home()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---------- helpers ----------
    def write_script(self, name: str, code: str) -> Path:
        path = self.tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code, encoding="utf-8")
        return path

    def make_home(self, **overrides) -> Path:
        self._home_counter += 1
        home = self.tmp / f"home-{self._home_counter}"
        home.mkdir(parents=True)
        shutil.copy2(COMPAT_DB, home / "compatibility.json")
        runtime = REAL_MONTY or REAL_PYTHON
        config = {
            "fallback_policy": "ask",
            "trusted_paths": [],
            "monty_path": os.path.abspath(runtime),
            "cpython_path": os.path.abspath(REAL_PYTHON),
            "cache_enabled": True,
            "cache_max_entries": 64,
        }
        config.update(overrides)
        (home / "config.json").write_text(json.dumps(config), encoding="utf-8")
        return home

    def base_env(
        self, home: Path | None = None, extra: dict[str, str] | None = None
    ) -> dict[str, str]:
        env = os.environ.copy()
        target_home = home if home is not None else self.default_home
        env["SMARTPY_HOME"] = str(target_home)
        pythonpath = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = str(REPO_ROOT) + (os.pathsep + pythonpath if pythonpath else "")
        if extra:
            env.update(extra)
        return env

    def run_smartpy(
        self,
        args: list[str],
        *,
        home: Path | None = None,
        input_text: str | bytes | None = None,
        env_extra: dict[str, str] | None = None,
        cwd: Path | None = None,
        timeout: float = 20.0,
    ) -> subprocess.CompletedProcess[str]:
        payload = input_text.decode() if isinstance(input_text, bytes) else input_text
        return subprocess.run(
            [*SMARTPY_COMMAND, *args],
            input=payload,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            timeout=timeout,
            cwd=str(cwd) if cwd is not None else None,
            env=self.base_env(home, env_extra),
            check=False,
        )

    def check_json(
        self,
        code: str | None = None,
        script: Path | str | None = None,
        *,
        home: Path | None = None,
        extra: list[str] | None = None,
        input_text: str | bytes | None = None,
    ) -> dict:
        args = ["--check", "--json", *(extra or [])]
        if code is not None:
            args.extend(["-c", code])
        else:
            assert script is not None
            args.append(str(script))
        result = self.run_smartpy(args, home=home, input_text=input_text)
        self.assertEqual(
            result.returncode,
            0,
            f"stdout={result.stdout}\nstderr={result.stderr}",
        )
        return json.loads(result.stdout)

    def run_in_pty(
        self, args: list[str], home: Path, answer: bytes, timeout: float = 10.0
    ) -> tuple[int, str]:
        env = self.base_env(home)
        master, slave = pty.openpty()
        proc = subprocess.Popen(
            [*SMARTPY_COMMAND, *args],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=env,
            close_fds=True,
        )
        os.close(slave)
        output = b""
        sent = False
        deadline = time.monotonic() + timeout
        try:
            while time.monotonic() < deadline:
                readable, _, _ = select.select([master], [], [], 0.1)
                if readable:
                    try:
                        chunk = os.read(master, 4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    output += chunk
                    if not sent and b"[y/N]" in output:
                        os.write(master, answer + b"\n")
                        sent = True
                if proc.poll() is not None:
                    while True:
                        readable, _, _ = select.select([master], [], [], 0.05)
                        if not readable:
                            break
                        try:
                            chunk = os.read(master, 4096)
                        except OSError:
                            break
                        if not chunk:
                            break
                        output += chunk
                    break
            if proc.poll() is None:
                # The PTY master can report EIO just before the child is
                # reaped; give the process a short grace period before failing.
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
                    self.fail(
                        f"interactive smartpy did not finish within {timeout}s: {output!r}"
                    )
            returncode = proc.wait(timeout=2)
        finally:
            os.close(master)
        return returncode, output.decode("utf-8", "replace")
