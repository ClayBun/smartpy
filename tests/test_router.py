"""Router CLI, process execution, fallback, cache and installer tests."""

from __future__ import annotations

import importlib.util
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from support import (  # noqa: E402
    COMPAT_DB,
    CPYTHON_NOTICE,
    FIXTURES,
    MONTY_EXPECTED_VERSION,
    REAL_MONTY,
    REAL_PYTHON,
    REPO_ROOT,
    TERMUX,
    SmartPyBase,
    parseable_as_python,
    python_at_least,
    require_monty,
)


class TestAuditAndInfo(SmartPyBase):
    def test_version_help_info(self) -> None:
        r = self.run_smartpy(["--version"])
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "smartpy 1.0.0")

        r = self.run_smartpy(["--help"])
        self.assertEqual(r.returncode, 0)
        self.assertIn("AUTO", r.stdout)
        self.assertIn("--allow-cpython-fallback", r.stdout)
        self.assertIn("fallback_policy", r.stdout)

        info = json.loads(self.run_smartpy(["--info", "--json"]).stdout)
        self.assertEqual(info["smartpy_version"], "1.0.0")
        self.assertEqual(info["analyzer_version"], "1")
        self.assertTrue(os.path.isabs(info["monty_path"]))
        self.assertTrue(os.path.isabs(info["cpython_path"]))
        self.assertEqual(info["monty_verified_version"], MONTY_EXPECTED_VERSION)
        self.assertEqual(info["fallback_policy"], "ask")
        self.assertEqual(info["compatibility_db_sha256"], self.db_sha256())
        self.assertEqual(info["monty_source_commit"], "39a02a1feb657ce151dd52afa4f00441f44164ac")
        self.assertTrue(info["cpython_path_version"].startswith("Python "))
        if REAL_MONTY:
            self.assertEqual(info["monty_path_version"], MONTY_EXPECTED_VERSION)
        # Human-readable output works as well.
        text = self.run_smartpy(["--info"])
        self.assertEqual(text.returncode, 0, text.stderr)
        self.assertIn("SmartPy 1.0.0", text.stdout)
        self.assertIn("fallback_policy: ask", text.stdout)

    @staticmethod
    def db_sha256() -> str:
        import hashlib

        return hashlib.sha256(COMPAT_DB.read_bytes()).hexdigest()

    def test_existing_python_untouched(self) -> None:
        r = subprocess.run(
            [REAL_PYTHON, "-c", "import sys; print(sys.implementation.name)"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "cpython")
        python3 = shutil.which("python3")
        self.assertIsNotNone(python3)
        r = subprocess.run(
            [python3, "-c", "print('python3-ok')"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "python3-ok")
        if TERMUX:
            # Termux-specific alias/package checks are meaningful only there.
            none = shutil.which("python")
            if none:
                r = subprocess.run(
                    [none, "-c", "print('python-alias-ok')"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                self.assertEqual(r.returncode, 0)
                self.assertEqual(r.stdout.strip(), "python-alias-ok")
            pip = shutil.which("pip")
            if pip:
                r = subprocess.run(
                    [pip, "--version"], capture_output=True, text=True, timeout=10, check=False
                )
                self.assertEqual(r.returncode, 0)
            for tool in ("pip3", "bun"):
                path = shutil.which(tool)
                if path:
                    r = subprocess.run(
                        [path, "--version"],
                        capture_output=True,
                        text=True,
                        timeout=10,
                        check=False,
                    )
                    self.assertEqual(r.returncode, 0)


class TestFakeRuntimeRouting(SmartPyBase):
    """Routing tests that do not need a real Monty binary."""

    def make_fake_monty(self) -> tuple[Path, Path]:
        log = self.tmp / "fake-monty.log"
        wrapper = self.tmp / "fake-monty-native"
        wrapper.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$*\" >> {shlex.quote(str(log))}\n"
            f'exec {shlex.quote(REAL_PYTHON)} "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        return wrapper, log

    def test_auto_routes_compatible_to_monty_and_incompatible_to_cpython(self) -> None:
        wrapper, log = self.make_fake_monty()
        home = self.make_home(monty_path=str(wrapper), fallback_policy="ask", cache_enabled=False)
        compatible = self.write_script("ok.py", "print('fake-monty-ran', sum(range(5)))\n")
        r = self.run_smartpy([str(compatible)], home=home)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("fake-monty-ran 10", r.stdout)
        self.assertNotIn(CPYTHON_NOTICE, r.stderr)
        lines = log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines, [str(compatible)])

        # Incompatible code is refused without invocation unless authorized.
        log.unlink()
        incompatible = self.write_script(
            "fallback.py", "import sqlite3\nprint('cpython-ran', bool(sqlite3.sqlite_version))\n"
        )
        refused = self.run_smartpy([str(incompatible)], home=home)
        self.assertEqual(refused.returncode, 77, refused.stderr)
        self.assertFalse(log.exists())

        r = self.run_smartpy(["--allow-cpython-fallback", str(incompatible)], home=home)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("cpython-ran True", r.stdout)
        self.assertIn("automatic fallback", r.stderr)
        self.assertFalse(log.exists(), "Monty must not run before falling back")

    def test_forced_monty_reports_incompatibility_without_switching(self) -> None:
        wrapper, log = self.make_fake_monty()
        home = self.make_home(monty_path=str(wrapper), cache_enabled=False)
        marker = self.tmp / "forced-marker"
        script = self.write_script(
            "forced.py",
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n"
            "import sqlite3\nprint('no')\n",
        )
        r = self.run_smartpy(["--runtime", "monty", str(script)], home=home)
        self.assertEqual(r.returncode, 1, f"{r.stdout}\n{r.stderr}")
        self.assertIn("cannot run", r.stderr)
        self.assertIn("unsupported_import", r.stderr)
        self.assertNotIn(CPYTHON_NOTICE, r.stderr)
        self.assertFalse(marker.exists())
        self.assertFalse(log.exists())

    def test_runtime_error_in_monty_is_returned_not_retried(self) -> None:
        wrapper, log = self.make_fake_monty()
        home = self.make_home(monty_path=str(wrapper), cache_enabled=False)
        script = self.write_script(
            "runtime_error.py",
            "print('RUN', flush=True)\nraise ValueError('boom')\nprint('NEVER')\n",
        )
        checked = self.check_json(script=script, home=home)
        self.assertTrue(checked["monty_compatible"], checked)
        r = self.run_smartpy([str(script)], home=home)
        self.assertEqual(r.returncode, 1, f"{r.stdout}\n{r.stderr}")
        self.assertEqual(r.stdout.count("RUN"), 1, r.stdout)
        self.assertIn("ValueError: boom", r.stderr)
        self.assertNotIn("NEVER", r.stdout)
        self.assertNotIn(CPYTHON_NOTICE, r.stderr)
        self.assertEqual(len(log.read_text(encoding="utf-8").splitlines()), 1)

    def test_runtime_error_fixture_not_retried(self) -> None:
        home = self.make_home(cache_enabled=False)
        script = FIXTURES / "runtime_error_monty.py"
        checked = self.check_json(script=script, home=home)
        self.assertTrue(checked["monty_compatible"], checked)
        r = self.run_smartpy([str(script)], home=home)
        self.assertEqual(r.returncode, 1, f"{r.stdout}\n{r.stderr}")
        self.assertEqual(r.stdout.count("RUN"), 1)
        self.assertNotIn("NEVER", r.stdout)
        self.assertNotIn(CPYTHON_NOTICE, r.stderr)


class TestCPythonRouting(SmartPyBase):
    def test_cpython_required_features_route_and_run(self) -> None:
        cases = {
            "numpy": (
                "import numpy as np\nprint(np.array([1, 2]))\n",
                1,
                "ModuleNotFoundError",
                "No module named 'numpy'",
                None,
            ),
            "requests": (
                "import requests\nprint(requests.__name__)\n",
                1,
                "ModuleNotFoundError",
                "No module named 'requests'",
                None,
            ),
            "pip_third_party": (
                "import pip\nprint('pip', pip.__version__)\n",
                0,
                "pip ",
                None,
                None,
            ),
            "sqlite3_stdlib": (
                "import sqlite3\nprint('sqlite', len(sqlite3.sqlite_version) > 0)\n",
                0,
                "sqlite True",
                None,
                None,
            ),
            "logging_stdlib": (
                "import logging\nprint('logging', logging.getLogger('x').name)\n",
                0,
                "logging x",
                None,
                None,
            ),
            "user_exception": (
                "class MyError(Exception):\n    pass\n"
                "try:\n    raise MyError('boom')\n"
                "except MyError as exc:\n    print('caught', exc)\n",
                0,
                "caught boom",
                None,
                None,
            ),
            "type_alias": (
                "type Vec = list[int]\nprint('alias', Vec.__name__)\n",
                0,
                "alias Vec",
                None,
                (3, 12),
            ),
            "async_with": (
                "import asyncio\n"
                "class Ctx:\n"
                "    async def __aenter__(self):\n        return 7\n"
                "    async def __aexit__(self, *args):\n        return False\n"
                "async def main():\n"
                "    async with Ctx() as value:\n        print('async-with', value)\n"
                "asyncio.run(main())\n",
                0,
                "async-with 7",
                None,
                None,
            ),
            "tstring": (
                "x = 2\nprint('tstring', type(t'value {x}').__name__)\n",
                0,
                "tstring Template",
                None,
                (3, 14),
            ),
            "async_generator": (
                "import asyncio\n"
                "async def gen():\n    yield 1\n    yield 2\n"
                "async def main():\n"
                "    print('agen', [x async for x in gen()])\n"
                "asyncio.run(main())\n",
                0,
                "agen [1, 2]",
                None,
                None,
            ),
        }
        for name, (code, expected_rc, expected_out, expected_err, min_version) in cases.items():
            with self.subTest(name=name):
                if min_version is not None and not python_at_least(*min_version):
                    continue
                if not parseable_as_python(code):
                    continue
                # numpy/requests may be installed in some developer environments.
                if name in ("numpy", "requests") and importlib.util.find_spec(name) is not None:
                    expected_rc = 0
                    expected_out = "requests" if name == "requests" else "1"
                    expected_err = None
                # Prefix the filename so CPython's script-directory import does
                # not accidentally shadow the module under test (e.g. numpy.py).
                script = self.write_script(f"case_{name}.py", code)
                checked = self.check_json(script=script)
                self.assertFalse(checked["monty_compatible"], checked)
                self.assertEqual(checked["recommended_runtime"], "cpython")

                # Default policy=ask, non-interactive: refuse without executing.
                marker = self.tmp / f"{name}.marker"
                probe = self.write_script(
                    f"case_{name}-probe.py",
                    f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n{code}",
                )
                refused = self.run_smartpy([str(probe)])
                self.assertEqual(refused.returncode, 77, f"{refused.stdout}\n{refused.stderr}")
                self.assertIn("[smartpy] CPython fallback refused", refused.stderr)
                self.assertFalse(marker.exists())

                # Explicit authorization permits the CPython fallback.
                result = self.run_smartpy(["--allow-cpython-fallback", str(script)])
                self.assertEqual(
                    result.returncode, expected_rc, f"{result.stdout}\n{result.stderr}"
                )
                self.assertIn(CPYTHON_NOTICE, result.stderr)
                self.assertIn("automatic fallback", result.stderr)
                combined = result.stdout + "\n" + result.stderr
                self.assertIn(expected_out, combined)
                if expected_err:
                    self.assertIn(expected_err, combined)

    def test_explicit_cpython_does_not_require_fallback_flag(self) -> None:
        script = self.write_script(
            "forced.py", "import sqlite3\nprint('forced-cpython', bool(sqlite3.sqlite_version))\n"
        )
        result = self.run_smartpy(["--runtime", "cpython", str(script)])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("forced-cpython True", result.stdout)
        self.assertIn(CPYTHON_NOTICE, result.stderr)
        self.assertIn("explicit --runtime cpython", result.stderr)

    def test_arguments_stdin_env_cwd_exit_codes_and_no_shell(self) -> None:
        injection_marker = self.tmp / "injected"
        script = self.write_script(
            "io_test.py",
            "import os, sys\n"
            "print('argv', sys.argv[1:])\n"
            "print('cwd', os.getcwd())\n"
            "print('env', os.environ.get('SMARTPY_TEST_ENV'))\n"
            "print('errline', file=sys.stderr)\n"
            "sys.exit(7)\n",
        )
        workdir = self.tmp / "workdir"
        workdir.mkdir()
        weird = f"; touch {injection_marker}"
        result = self.run_smartpy(
            [
                "--allow-cpython-fallback",
                str(script),
                "a",
                weird,
                "$(touch " + str(injection_marker) + ")",
            ],
            cwd=workdir,
            env_extra={"SMARTPY_TEST_ENV": "env-value"},
        )
        self.assertEqual(result.returncode, 7, f"{result.stdout}\n{result.stderr}")
        self.assertIn(CPYTHON_NOTICE, result.stderr)
        self.assertIn("env env-value", result.stdout)
        self.assertIn(f"cwd {workdir}", result.stdout)
        self.assertIn("errline", result.stderr)
        self.assertIn(weird, result.stdout)
        self.assertFalse(injection_marker.exists())

        # -c with CPython args preserves Python's sys.argv convention.
        result = self.run_smartpy(
            ["--runtime", "cpython", "-c", "import sys; print(sys.argv)", "arg1", "--flag"]
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("['-c', 'arg1', '--flag']", result.stdout)

        # Script from stdin routes to CPython and keeps '-' as argv[0].
        code = "import sys\nprint('stdin-args', sys.argv, 'rest', repr(sys.stdin.read()))\n"
        result = self.run_smartpy(["--allow-cpython-fallback", "-", "x"], input_text=code)
        self.assertEqual(result.returncode, 0, f"{result.stdout}\n{result.stderr}")
        self.assertIn("stdin-args ['-', 'x'] rest ''", result.stdout)

        # Standard input is passed to a CPython -c program (Monty has no stdin).
        result = self.run_smartpy(
            [
                "--allow-cpython-fallback",
                "-c",
                "import sys; print('input=', sys.stdin.read().strip())",
            ],
            input_text="hello stdin\n",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("input= hello stdin", result.stdout)
        self.assertIn(CPYTHON_NOTICE, result.stderr)

        # Monty path handles -c directly and leaves no CPython notice.
        result = self.run_smartpy(["-c", "print('monty-c', 6 * 7)"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("monty-c 42", result.stdout)
        self.assertNotIn(CPYTHON_NOTICE, result.stderr)

        # Monty has no script argument support: forced Monty reports it.
        result = self.run_smartpy(["--runtime", "monty", str(script), "x"])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("monty_cli_arguments_unsupported", result.stderr)

    def test_explicit_cpython_stdin_passthrough(self) -> None:
        result = self.run_smartpy(
            ["--runtime", "cpython", "-c", "import sys; print(sys.stdin.read().strip())"],
            input_text="explicit-stdin\n",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("explicit-stdin", result.stdout)
        self.assertIn("explicit --runtime cpython", result.stderr)
        self.assertIn(CPYTHON_NOTICE, result.stderr)


class TestErrorsAndProcesses(SmartPyBase):
    def test_syntax_error_handling(self) -> None:
        bad = self.write_script("bad.py", "print('broken'\n")
        # AUTO: a syntax error cannot be verified for Monty, so the CPython
        # fallback policy applies. The default non-interactive policy refuses
        # without executing anything.
        r = self.run_smartpy([str(bad)])
        self.assertEqual(r.returncode, 77, f"{r.stdout}\n{r.stderr}")
        self.assertIn("CPython fallback refused", r.stderr)
        self.assertIn("syntax error", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

        # Explicitly authorized fallback executes CPython and preserves its
        # standard SyntaxError report and exit status 1.
        r = self.run_smartpy(["--allow-cpython-fallback", str(bad)])
        self.assertEqual(r.returncode, 1, f"{r.stdout}\n{r.stderr}")
        self.assertIn("CPython selected", r.stderr)
        self.assertIn("SyntaxError", r.stderr)

        r = self.run_smartpy(["--runtime", "monty", str(bad)])
        self.assertEqual(r.returncode, 2)
        self.assertIn("syntax error", r.stderr)
        self.assertNotIn("CPython selected", r.stderr)

        r = self.run_smartpy(["--runtime", "cpython", str(bad)])
        self.assertEqual(r.returncode, 1)
        self.assertIn("SyntaxError", r.stderr)
        self.assertIn("CPython selected", r.stderr)

        checked = self.check_json(script=bad)
        self.assertFalse(checked["monty_compatible"])
        self.assertIsNotNone(checked["parse_error"])
        self.assertEqual(checked["parse_error"]["line"], 1)

    def test_import_and_runtime_errors(self) -> None:
        missing = self.write_script(
            "missing_import.py", "import definitely_missing_smartpy_module\nprint('no')\n"
        )
        r = self.run_smartpy(["--allow-cpython-fallback", str(missing)])
        self.assertEqual(r.returncode, 1)
        self.assertIn("ModuleNotFoundError", r.stderr)
        self.assertIn("CPython selected", r.stderr)

        checked = self.check_json(script=missing)
        self.assertFalse(checked["monty_compatible"])
        self.assertEqual(checked["reasons"][0]["code"], "unsupported_import")

        r = self.run_smartpy(["--runtime", "monty", str(missing)])
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("ModuleNotFoundError", r.stderr)

    def test_missing_and_non_executable_runtimes(self) -> None:
        script = self.write_script("one.py", "print('one')\n")
        home = self.make_home(monty_path="/nonexistent/smartpy/monty-native")
        r = self.run_smartpy([str(script)], home=home)
        self.assertEqual(r.returncode, 127)
        self.assertIn("runtime executable not found", r.stderr)
        self.assertNotIn("CPython selected", r.stderr)

        home = self.make_home(cpython_path="/nonexistent/smartpy/python3")
        r = self.run_smartpy(["--runtime", "cpython", str(script)], home=home)
        self.assertEqual(r.returncode, 127)
        self.assertIn("runtime executable not found", r.stderr)

        not_exec = self.tmp / "not_executable"
        not_exec.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        os.chmod(not_exec, stat.S_IRUSR | stat.S_IWUSR)
        home = self.make_home(monty_path=str(not_exec))
        r = self.run_smartpy([str(script)], home=home)
        self.assertEqual(r.returncode, 126)
        self.assertIn("is not executable", r.stderr)

    def test_permission_error_unreadable_script(self) -> None:
        script = self.write_script("unreadable.py", "print(1)\n")
        os.chmod(script, 0)
        try:
            try:
                with open(script, "rb"):
                    pass
                self.skipTest("current user can still read mode-000 file")
            except PermissionError:
                pass
            r = self.run_smartpy([str(script)])
            self.assertEqual(r.returncode, 2)
            self.assertIn("cannot read script", r.stderr)
        finally:
            os.chmod(script, stat.S_IRUSR | stat.S_IWUSR)

    def test_timeout_returns_124_for_both_runtimes(self) -> None:
        r = self.run_smartpy(["--timeout", "0.3", "-c", "while True:\n    pass\n"])
        self.assertEqual(r.returncode, 124, r.stderr)
        self.assertIn("timeout after", r.stderr)

        slow = self.write_script("slow.py", "import time\ntime.sleep(10)\n")
        r = self.run_smartpy(["--runtime", "cpython", "--timeout", "0.3", str(slow)])
        self.assertEqual(r.returncode, 124, r.stderr)
        self.assertIn("timeout after", r.stderr)
        self.assertIn("CPython selected", r.stderr)

    def _wait_for_child(self, pid: int, timeout: float = 5.0) -> bool:
        children_file = Path(f"/proc/{pid}/task/{pid}/children")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if children_file.read_text(encoding="ascii").strip():
                    return True
            except OSError:
                return False
            if not Path("/proc").is_dir():
                return False
            time.sleep(0.01)
        return False

    def test_interrupt_returns_130_for_both_runtimes(self) -> None:
        for args in (
            ["--runtime", "cpython", "-c", "import time; time.sleep(10)"],
            ["-c", "while True:\n    pass\n"],
        ):
            with self.subTest(args=args):
                proc = subprocess.Popen(
                    [*self.command, *args],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=self.base_env(),
                )
                try:
                    if not self._wait_for_child(proc.pid):
                        time.sleep(0.6)
                    self.assertIsNone(proc.poll(), "process exited before SIGINT")
                    proc.send_signal(2)  # SIGINT
                    _out, err = proc.communicate(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    _out, err = proc.communicate()
                    self.fail(f"did not exit after SIGINT: {err}")
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=2)
                self.assertEqual(proc.returncode, 130, err)
                self.assertIn("interrupted", err)

    def test_usage_errors(self) -> None:
        for args in (
            [],
            ["--runtime"],
            ["--runtime", "bogus", "-c", "print(1)"],
            ["--timeout", "0", "-c", "print(1)"],
            ["--timeout", "nan", "-c", "print(1)"],
            ["--timeout", "inf", "-c", "print(1)"],
            ["--mount"],
            ["--runtime", "cpython", "--mount", "a::/b", "-c", "print(1)"],
            ["--info", "script.py"],
            ["--json", "-c", "print(1)"],
            ["--unknown", "-c", "print(1)"],
            [
                "--",
            ],
        ):
            with self.subTest(args=args):
                r = self.run_smartpy(args)
                self.assertEqual(r.returncode, 2, f"{r.stdout}\n{r.stderr}")
                self.assertIn("smartpy:", r.stderr)


class TestCacheAndRepeatedExecution(SmartPyBase):
    def test_cache_hit_miss_invalidation_and_no_cache(self) -> None:
        home = self.make_home(cache_enabled=True, cache_max_entries=8)
        script = self.write_script("cached.py", "print('cache', 1)\n")

        first = self.check_json(script=script, home=home)
        self.assertFalse(first["cache_hit"])
        second = self.check_json(script=script, home=home)
        self.assertTrue(second["cache_hit"])
        self.assertEqual(first["reasons"], second["reasons"])
        self.assertEqual(first["monty_compatible"], second["monty_compatible"])

        cache_files = list((home / "cache" / "analysis").glob("*.json"))
        self.assertEqual(len(cache_files), 1)

        script.write_text("print('cache', 2)\n", encoding="utf-8")
        third = self.check_json(script=script, home=home)
        self.assertFalse(third["cache_hit"])
        fourth = self.check_json(script=script, home=home)
        self.assertTrue(fourth["cache_hit"])

        cache_before = sorted(p.name for p in (home / "cache" / "analysis").glob("*.json"))
        bypass = self.check_json(script=script, home=home, extra=["--no-cache"])
        self.assertFalse(bypass["cache_hit"])
        # A no-cache analysis must not read, replace, or remove cached entries.
        self.assertEqual(
            sorted(p.name for p in (home / "cache" / "analysis").glob("*.json")),
            cache_before,
        )

        # Monty mounts change compatibility and must not reuse the no-mount entry.
        data = self.tmp / "cache-data"
        data.mkdir()
        fs_script = self.write_script("fs.py", "open('a.txt').read()\n")
        no_mount = self.check_json(script=fs_script, home=home)
        self.assertFalse(no_mount["monty_compatible"])
        with_mount = self.check_json(
            script=fs_script, home=home, extra=["-m", f"{data}::/data::ro"]
        )
        self.assertTrue(with_mount["monty_compatible"])
        self.assertTrue(with_mount["has_mount"])

    def test_cache_tampering_is_rejected(self) -> None:
        home = self.make_home(cache_enabled=True)
        script = self.write_script("tamper.py", "import sqlite3\nprint('no')\n")
        first = self.check_json(script=script, home=home)
        self.assertFalse(first["monty_compatible"])
        self.assertFalse(first["cache_hit"])
        cache_file = next((home / "cache" / "analysis").glob("*.json"))

        original = json.loads(cache_file.read_text(encoding="utf-8"))
        tampers = []

        forged = json.loads(json.dumps(original))
        forged["result"]["reasons"] = []
        forged["result"]["compatible"] = True
        forged["result"]["recommended_runtime"] = "monty"
        tampers.append(("forged compatible", forged))

        forged = json.loads(json.dumps(original))
        forged["result"]["compatible"] = "yes"
        tampers.append(("wrong type", forged))

        forged = json.loads(json.dumps(original))
        forged["result"]["compatibility_db_sha256"] = "0" * 64
        tampers.append(("wrong db sha", forged))

        forged = json.loads(json.dumps(original))
        forged["result"]["monty_version"] = "monty-runtime 999.0.0"
        tampers.append(("wrong monty version", forged))

        forged = json.loads(json.dumps(original))
        forged["analyzer_version"] = "0"
        tampers.append(("wrong analyzer", forged))

        forged = json.loads(json.dumps(original))
        forged["cache_key"] = "0" * 64
        tampers.append(("wrong key", forged))

        forged = json.loads(json.dumps(original))
        forged["cache_schema_version"] = 999
        tampers.append(("wrong schema", forged))

        for name, payload in tampers:
            with self.subTest(name=name):
                cache_file.write_text(json.dumps(payload), encoding="utf-8")
                result = self.check_json(script=script, home=home)
                self.assertFalse(result["monty_compatible"], result)
                self.assertFalse(result["cache_hit"], result)
                # The rejected entry was replaced with a valid one.
                rewritten = self.check_json(script=script, home=home)
                self.assertTrue(rewritten["cache_hit"], rewritten)
                # Re-read the valid entry for the next tamper.
                cache_file = next((home / "cache" / "analysis").glob("*.json"))
                original = json.loads(cache_file.read_text(encoding="utf-8"))

        cache_file.write_text("{not json\n", encoding="utf-8")
        result = self.check_json(script=script, home=home)
        self.assertFalse(result["cache_hit"])
        self.assertFalse(result["monty_compatible"])

    def test_cache_pruning_respects_max_entries_and_ignores_tmp(self) -> None:
        home = self.make_home(cache_enabled=True, cache_max_entries=3)
        cache_dir = home / "cache" / "analysis"
        cache_dir.mkdir(parents=True)
        now = time.time()
        for index in range(8):
            stale = cache_dir / f"stale-{index}.json"
            stale.write_text("{}", encoding="utf-8")
            os.utime(stale, (now - 1000 - index, now - 1000 - index))
        tmp_file = cache_dir / ".tmp-leftover"
        tmp_file.write_text("partial", encoding="utf-8")

        script = self.write_script("prune.py", "print('prune')\n")
        result = self.check_json(script=script, home=home)
        self.assertTrue(result["monty_compatible"])
        entries = [p for p in cache_dir.iterdir() if p.name.endswith(".json")]
        self.assertLessEqual(len(entries), 3)
        self.assertEqual(len(entries), 3)
        # In-progress temp files are not counted or pruned by the entry limit.
        self.assertTrue(tmp_file.exists())

    def test_cache_disabled_does_not_write(self) -> None:
        home = self.make_home(cache_enabled=False)
        script = self.write_script("disabled.py", "print('x')\n")
        first = self.check_json(script=script, home=home)
        self.assertFalse(first["cache_hit"])
        second = self.check_json(script=script, home=home)
        self.assertFalse(second["cache_hit"])
        self.assertFalse(
            (home / "cache" / "analysis").exists()
            and any((home / "cache" / "analysis").glob("*.json"))
        )

    def test_repeated_execution_is_stable(self) -> None:
        script = self.write_script("repeat.py", "print('repeat-ok', sum(range(10)))\n")
        for _ in range(8):
            r = self.run_smartpy([str(script)])
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("repeat-ok 45", r.stdout)
            self.assertNotIn(CPYTHON_NOTICE, r.stderr)

    @require_monty
    def test_missing_monty_binary_after_cache_hit(self) -> None:
        # Cache stores analysis only; execution must still find the runtime.
        home = self.make_home(cache_enabled=True)
        script = self.write_script("cached_missing.py", "print('x')\n")
        self.check_json(script=script, home=home)
        (home / "config.json").write_text(
            json.dumps(
                {
                    "fallback_policy": "ask",
                    "trusted_paths": [],
                    "monty_path": "/nonexistent/monty-native",
                    "cpython_path": REAL_PYTHON,
                    "cache_enabled": True,
                    "cache_max_entries": 64,
                }
            ),
            encoding="utf-8",
        )
        r = self.run_smartpy([str(script)], home=home)
        self.assertEqual(r.returncode, 127, r.stderr)


class TestInstallAndUninstall(SmartPyBase):
    def make_fake_monty(self, version: str = MONTY_EXPECTED_VERSION) -> Path:
        wrapper = self.tmp / "fake-monty-install"
        wrapper.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = "--version" ]; then\n'
            f"  printf '%s\\n' {shlex.quote(version)}\n"
            "  exit 0\n"
            "fi\n"
            f'exec {shlex.quote(REAL_PYTHON)} "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        return wrapper

    def install_env(self, home: Path, bin_dir: Path, monty: Path, **extra: str) -> dict[str, str]:
        env = os.environ.copy()
        env["SMARTPY_HOME"] = str(home)
        env["SMARTPY_BIN_DIR"] = str(bin_dir)
        env["SMARTPY_PYTHON"] = REAL_PYTHON
        env["SMARTPY_MONTY"] = str(monty)
        env.pop("SMARTPY_BIN", None)
        env.update(extra)
        return env

    def run_installer(
        self, args: list[str], env: dict[str, str]
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["sh", str(REPO_ROOT / "install.sh"), *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
            check=False,
        )

    def run_uninstaller(
        self, script: Path, args: list[str], env: dict[str, str]
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["sh", str(script), *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
            check=False,
        )

    def test_installer_requires_verified_monty_and_never_overwrites_foreign(self) -> None:
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        home = self.tmp / "home"
        wrong = self.make_fake_monty("monty-runtime 0.0.0")
        r = self.run_installer([], self.install_env(home, bin_dir, wrong))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("version mismatch", r.stderr)
        self.assertFalse(home.exists())
        self.assertFalse((bin_dir / "smartpy").exists())

        missing = self.tmp / "does-not-exist"
        r = self.run_installer([], self.install_env(home, bin_dir, missing))
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(home.exists())

        foreign = bin_dir / "smartpy"
        foreign.write_text("#!/bin/sh\necho foreign\n", encoding="utf-8")
        foreign.chmod(0o755)
        good = self.make_fake_monty()
        r = self.run_installer([], self.install_env(home, bin_dir, good))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not a SmartPy launcher", r.stderr)
        self.assertIn("foreign", foreign.read_text(encoding="utf-8"))
        self.assertFalse(home.exists())

    def test_install_run_upgrade_and_uninstall(self) -> None:
        bin_dir = self.tmp / "bin"
        home = self.tmp / "home"
        monty = self.make_fake_monty()
        env = self.install_env(home, bin_dir, monty)

        dry = self.run_installer(["--dry-run"], env)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("dry run complete", dry.stdout)
        self.assertFalse(home.exists())
        self.assertFalse((bin_dir / "smartpy").exists())

        install = self.run_installer([], env)
        self.assertEqual(install.returncode, 0, install.stderr)
        launcher = bin_dir / "smartpy"
        self.assertTrue(launcher.is_file())
        self.assertTrue(os.access(launcher, os.X_OK))
        self.assertTrue((home / "smartpy" / "router.py").is_file())
        self.assertTrue((home / "compatibility.json").is_file())
        self.assertTrue((home / "uninstall.sh").is_file())
        config_before = json.loads((home / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(config_before["fallback_policy"], "ask")
        self.assertEqual(os.path.realpath(config_before["monty_path"]), os.path.realpath(monty))

        # Launcher works with only the installed home (no PYTHONPATH to repo).
        clean_env = os.environ.copy()
        clean_env.pop("PYTHONPATH", None)
        clean_env["SMARTPY_HOME"] = str(home)
        r = subprocess.run(
            [str(launcher), "--version"],
            capture_output=True,
            text=True,
            env=clean_env,
            timeout=15,
            check=False,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "smartpy 1.0.0")
        r = subprocess.run(
            [str(launcher), "-c", "print('installed-monty', 6 * 7)"],
            capture_output=True,
            text=True,
            env=clean_env,
            timeout=15,
            check=False,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("installed-monty 42", r.stdout)
        self.assertNotIn(CPYTHON_NOTICE, r.stderr)
        r = subprocess.run(
            [str(launcher), "--info", "--json"],
            capture_output=True,
            text=True,
            env=clean_env,
            timeout=15,
            check=False,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        info = json.loads(r.stdout)
        self.assertEqual(info["home"], str(home))
        self.assertEqual(info["compatibility_db"], str(home / "compatibility.json"))
        self.assertIn("smartpy", info["router"])

        # An existing user config is preserved on reinstall.
        config = dict(config_before)
        config["fallback_policy"] = "deny"
        config["cache_max_entries"] = 32
        (home / "config.json").write_text(json.dumps(config), encoding="utf-8")
        reinstall = self.run_installer([], env)
        self.assertEqual(reinstall.returncode, 0, reinstall.stderr)
        self.assertIn("preserved existing", reinstall.stdout)
        after = json.loads((home / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(after["fallback_policy"], "deny")
        self.assertEqual(after["cache_max_entries"], 32)

        # Uninstall dry-run and real uninstall remove only SmartPy files.
        keep = self.tmp / "keep.txt"
        keep.write_text("keep", encoding="utf-8")
        other_tool = bin_dir / "other-tool"
        other_tool.write_text("#!/bin/sh\necho other\n", encoding="utf-8")
        uninstall_env = dict(env)
        uninstall_env["SMARTPY_BIN"] = str(launcher)
        uninstall_env.pop("SMARTPY_BIN_DIR", None)
        uninstall = home / "uninstall.sh"
        dry_un = self.run_uninstaller(uninstall, ["--dry-run"], uninstall_env)
        self.assertEqual(dry_un.returncode, 0, dry_un.stderr)
        self.assertTrue(home.exists() and launcher.exists())
        real_un = self.run_uninstaller(uninstall, [], uninstall_env)
        self.assertEqual(real_un.returncode, 0, real_un.stderr)
        self.assertFalse(home.exists())
        self.assertFalse(launcher.exists())
        self.assertTrue(bin_dir.exists())
        self.assertTrue(other_tool.exists())
        self.assertTrue(keep.exists())

        # A foreign launcher must be refused and preserved.
        env2 = self.install_env(self.tmp / "home2", bin_dir, monty)
        self.assertEqual(self.run_installer([], env2).returncode, 0)
        home2 = self.tmp / "home2"
        foreign = bin_dir / "smartpy"
        foreign.write_text("#!/bin/sh\necho foreign-again\n", encoding="utf-8")
        foreign.chmod(0o755)
        env2_un = dict(env2)
        env2_un["SMARTPY_BIN"] = str(foreign)
        refused = self.run_uninstaller(home2 / "uninstall.sh", [], env2_un)
        self.assertNotEqual(refused.returncode, 0)
        self.assertTrue(foreign.exists())
        self.assertTrue(home2.exists())

        # Dangerous homes are refused rather than removed.
        env_root = dict(env)
        env_root["SMARTPY_HOME"] = "/"
        env_root["SMARTPY_BIN"] = str(self.tmp / "no-such-bin")
        refused = self.run_uninstaller(REPO_ROOT / "uninstall.sh", [], env_root)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("refusing unsafe", refused.stderr)

    def test_installer_dry_run_does_not_write(self) -> None:
        bin_dir = self.tmp / "bin-dry"
        home = self.tmp / "home-dry"
        monty = self.make_fake_monty()
        env = self.install_env(home, bin_dir, monty)
        r = self.run_installer(["--dry-run"], env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("would install launcher", r.stdout)
        self.assertFalse(home.exists())
        self.assertFalse(bin_dir.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
