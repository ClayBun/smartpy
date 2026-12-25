"""Security, fallback-policy and Monty mount-restriction tests."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from support import (  # noqa: E402
    CPYTHON_NOTICE,
    REPO_ROOT,
    SmartPyBase,
    require_monty,
)


class TestFallbackPolicy(SmartPyBase):
    SCRIPT_CODE = "import sqlite3\nprint('fallback-ran', bool(sqlite3.sqlite_version))\n"

    def test_policy_allow_and_trusted_paths(self) -> None:
        trusted_dir = self.tmp / "trusted"
        trusted_dir.mkdir()
        inside = self.write_script("trusted/inside.py", self.SCRIPT_CODE)
        outside = self.write_script("outside.py", self.SCRIPT_CODE)

        home_allow = self.make_home(fallback_policy="allow")
        r = self.run_smartpy([str(outside)], home=home_allow)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("fallback-ran True", r.stdout)
        self.assertIn("fallback_policy=allow", r.stderr)

        home_ask = self.make_home(
            fallback_policy="ask", trusted_paths=[str(trusted_dir)]
        )
        r = self.run_smartpy([str(inside)], home=home_ask)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("fallback-ran True", r.stdout)
        self.assertIn("trusted_paths match", r.stderr)

        # A symlink inside a trusted directory must not launder an outside target.
        link = trusted_dir / "link.py"
        os.symlink(outside, link)
        r = self.run_smartpy([str(link)], home=home_ask)
        self.assertEqual(r.returncode, 77, f"{r.stdout}\n{r.stderr}")
        self.assertNotIn("fallback-ran", r.stdout)
        self.assertIn("trusted_paths", r.stderr)

        # A trusted exact file is allowed.
        home_file = self.make_home(fallback_policy="ask", trusted_paths=[str(outside)])
        r = self.run_smartpy([str(outside)], home=home_file)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("fallback-ran True", r.stdout)

    def test_policy_deny_and_explicit_authorization(self) -> None:
        trusted_dir = self.tmp / "trusted-deny"
        trusted_dir.mkdir()
        script = self.write_script("trusted-deny/inside.py", self.SCRIPT_CODE)
        home = self.make_home(
            fallback_policy="deny", trusted_paths=[str(trusted_dir)]
        )

        r = self.run_smartpy([str(script)], home=home)
        self.assertEqual(r.returncode, 77, f"{r.stdout}\n{r.stderr}")
        self.assertIn("fallback_policy=deny", r.stderr)
        self.assertNotIn("fallback-ran", r.stdout)

        r = self.run_smartpy(["--allow-cpython-fallback", str(script)], home=home)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("fallback-ran True", r.stdout)
        self.assertIn("explicit --allow-cpython-fallback", r.stderr)

        r = self.run_smartpy(["--runtime", "cpython", str(script)], home=home)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("fallback-ran True", r.stdout)
        self.assertIn("explicit --runtime cpython", r.stderr)
        self.assertIn(CPYTHON_NOTICE, r.stderr)

    def test_policy_ask_interactive_confirmation(self) -> None:
        script = self.write_script("interactive.py", self.SCRIPT_CODE)
        home = self.make_home(fallback_policy="ask")
        rc, output = self.run_in_pty([str(script)], home, b"y")
        self.assertEqual(rc, 0, output)
        self.assertIn("Allow CPython fallback", output)
        self.assertIn("interactive confirmation", output)
        self.assertIn("fallback-ran True", output)

        rc, output = self.run_in_pty([str(script)], home, b"n")
        self.assertEqual(rc, 77, output)
        self.assertIn("user declined", output)
        self.assertNotIn("fallback-ran", output)

    def test_invalid_configuration_and_compatibility_db(self) -> None:
        script = self.write_script("cfg.py", "print(1)\n")
        home = self.make_home()
        (home / "config.json").write_text("{bad json", encoding="utf-8")
        r = self.run_smartpy(["--check", str(script)], home=home)
        self.assertEqual(r.returncode, 78)
        self.assertIn("invalid configuration", r.stderr)
        self.assertIn("invalid JSON", r.stderr)

        for bad in (
            {"fallback_policy": "always"},
            {"trusted_paths": ["relative/path"]},
            {"monty_path": "monty-native"},
            {"cache_max_entries": 0},
            {"cache_enabled": "yes"},
        ):
            with self.subTest(bad=bad):
                home_bad = self.make_home(**bad)
                r = self.run_smartpy(["--check", str(script)], home=home_bad)
                self.assertEqual(r.returncode, 78, r.stderr)
                self.assertIn("invalid configuration", r.stderr)

        home_db = self.make_home()
        db = json.loads((home_db / "compatibility.json").read_text(encoding="utf-8"))
        db["supported_modules"].append("evil_module")
        (home_db / "compatibility.json").write_text(json.dumps(db), encoding="utf-8")
        r = self.run_smartpy(["--check", str(script)], home=home_db)
        self.assertEqual(r.returncode, 78)
        self.assertIn("integrity check failed", r.stderr)

        (home_db / "compatibility.json").unlink()
        r = self.run_smartpy(["--check", str(script)], home=home_db)
        self.assertEqual(r.returncode, 78)
        self.assertIn("cannot read compatibility database", r.stderr)


class TestMountSecurity(SmartPyBase):
    def test_mount_analysis_and_cpython_conflict(self) -> None:
        data_dir = self.tmp / "data"
        data_dir.mkdir()
        read_code = (
            "from pathlib import Path\n"
            "print('read:', Path('/data/a.txt').read_text().strip())\n"
        )
        mount = f"{data_dir}::/data::ro"
        checked = self.check_json(code=read_code, extra=["-m", mount])
        self.assertTrue(checked["monty_compatible"], checked)
        self.assertTrue(checked["requires_mount"])
        self.assertTrue(checked["has_mount"])
        checked = self.check_json(code=read_code)
        self.assertFalse(checked["monty_compatible"], checked)
        self.assertFalse(checked["has_mount"])

        marker = self.tmp / "mount-conflict-marker"
        script = self.write_script(
            "unsupported_with_mount.py",
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n"
            "import numpy\n",
        )
        r = self.run_smartpy(
            [
                "--allow-cpython-fallback",
                "-m",
                f"{data_dir}::/data::ro",
                str(script),
            ]
        )
        self.assertEqual(r.returncode, 2, f"{r.stdout}\n{r.stderr}")
        self.assertIn("refusing to run unrestricted CPython", r.stderr)
        self.assertFalse(marker.exists())

        r = self.run_smartpy(
            ["--runtime", "cpython", "-m", f"{data_dir}::/data::ro", "-c", "print(1)"]
        )
        self.assertEqual(r.returncode, 2)
        self.assertIn("Monty-only", r.stderr)

        # --check is allowed to combine CPython with mounts for analysis only.
        checked = self.check_json(
            code="print(1)", extra=["--runtime", "cpython", "-m", mount]
        )
        self.assertEqual(checked["runtime_requested"], "cpython")

    @require_monty
    def test_monty_mounts_read_write_overlay(self) -> None:
        data_dir = self.tmp / "data-mount"
        data_dir.mkdir()
        (data_dir / "a.txt").write_text("hello-mount\n", encoding="utf-8")
        mount = f"{data_dir}::/data::ro"
        read_code = (
            "from pathlib import Path\n"
            "print('read:', Path('/data/a.txt').read_text().strip())\n"
        )
        r = self.run_smartpy(["--runtime", "monty", "-m", mount, "-c", read_code])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("read: hello-mount", r.stdout)

        write_code = (
            "from pathlib import Path\n"
            "Path('/data/new.txt').write_text('denied')\n"
        )
        r = self.run_smartpy(["--runtime", "monty", "-m", mount, "-c", write_code])
        self.assertEqual(r.returncode, 1)
        self.assertIn("PermissionError", r.stderr)
        self.assertFalse((data_dir / "new.txt").exists())

        escape_code = "print(open('/etc/passwd').read())\n"
        r = self.run_smartpy(["--runtime", "monty", "-m", mount, "-c", escape_code])
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("root:", r.stdout)
        self.assertIn("PermissionError", r.stderr)

        # Without a mount, SmartPy refuses before execution.
        r = self.run_smartpy(["--runtime", "monty", "-c", read_code])
        self.assertEqual(r.returncode, 1)
        self.assertIn("filesystem_requires_mount", r.stderr)
        self.assertNotIn("hello-mount", r.stdout)

        rw_code = (
            "open('/data/written.txt', 'w').write('persisted'); "
            "print(open('/data/written.txt').read())\n"
        )
        r = self.run_smartpy(
            ["--runtime", "monty", "-m", f"{data_dir}::/data::rw", "-c", rw_code]
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("persisted", r.stdout)
        self.assertEqual(
            (data_dir / "written.txt").read_text(encoding="utf-8"), "persisted"
        )

        overlay_code = (
            "open('/data/overlay.txt', 'w').write('memory-only'); "
            "print('overlay-ok')\n"
        )
        r = self.run_smartpy(
            [
                "--runtime",
                "monty",
                "-m",
                f"{data_dir}::/data::overlay",
                "-c",
                overlay_code,
            ]
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("overlay-ok", r.stdout)
        self.assertFalse((data_dir / "overlay.txt").exists())

        fixture = REPO_ROOT / "tests" / "fixtures" / "needs_mount.py"
        checked = self.check_json(script=fixture)
        self.assertFalse(checked["monty_compatible"], checked)
        self.assertIn(
            "filesystem_requires_mount",
            {reason["code"] for reason in checked["reasons"]},
        )
