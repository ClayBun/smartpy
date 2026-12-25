#!/usr/bin/env python3
"""SmartPy benchmark: startup, routing overhead, execution and peak RSS.

Compares direct ``monty-native`` and direct ``python3`` with SmartPy AUTO
(-> Monty), SmartPy AUTO fallback (-> CPython), explicit CPython, and cached
vs uncached ``--check`` analysis.

The benchmark is read-only: it creates small temporary workloads and runs
them. If Monty is not installed, Monty-specific measurements are reported as
unavailable instead of being fabricated; CPython and analysis measurements
still run.

Example:
    python3 benchmarks/benchmark.py --runs 15 --json benchmarks/results/local.json
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import platform
import shlex
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

MONTY_SCRIPT = """\
def fib(n):
    a, b = 0, 1
    for _ in range(n):
        a, b = b, a + b
    return a

data = [fib(i) for i in range(12)]
print(sum(data), data[-1])
"""

CPYTHON_SCRIPT = """\
import sqlite3

conn = sqlite3.connect(":memory:")
row = conn.execute("select 40 + 2").fetchone()
print(row[0])
"""

MEMORY_HELPER = """\
import json, resource, subprocess, sys
cmd = sys.argv[1:]
proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
print(json.dumps({"rc": proc.returncode, "maxrss_kb": rss}))
"""


def percentile(values: list[float], pct: float) -> float:
    if len(values) == 1:
        return values[0]
    ordered = sorted(values)
    k = (len(ordered) - 1) * pct
    lower = int(k)
    upper = min(lower + 1, len(ordered) - 1)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (k - lower)


def time_command(cmd: list[str], runs: int, warmups: int = 2) -> dict[str, float]:
    env = os.environ.copy()
    for _ in range(warmups):
        subprocess.run(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, check=False
        )
    samples: list[float] = []
    for _ in range(runs):
        start = time.perf_counter()
        proc = subprocess.run(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, check=False
        )
        elapsed = time.perf_counter() - start
        if proc.returncode != 0:
            raise RuntimeError(f"command failed ({proc.returncode}): {cmd}")
        samples.append(elapsed)
    mean = statistics.mean(samples)
    stdev = statistics.stdev(samples) if len(samples) > 1 else 0.0
    return {
        "median_ms": statistics.median(samples) * 1000,
        "mean_ms": mean * 1000,
        "min_ms": min(samples) * 1000,
        "max_ms": max(samples) * 1000,
        "p95_ms": percentile(samples, 0.95) * 1000,
        "stdev_ms": stdev * 1000,
        "cv_percent": (stdev / mean * 100) if mean else 0.0,
        "runs": runs,
    }


def peak_rss_kb(python: str, cmd: list[str]) -> dict[str, object]:
    proc = subprocess.run(
        [python, "-c", MEMORY_HELPER, *cmd],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if proc.returncode != 0:
        return {"error": proc.stderr.strip()[:200]}
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {"error": proc.stdout.strip()[:200]}
    return data


def find_monty() -> str | None:
    candidate = os.environ.get("SMARTPY_TEST_MONTY") or shutil.which("monty-native")
    if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
        return os.path.abspath(candidate)
    return None


def resolve_smartpy(explicit: str | None) -> list[str]:
    if explicit:
        return shlex.split(explicit)
    env_bin = os.environ.get("SMARTPY_BIN")
    if env_bin:
        return [env_bin]
    found = shutil.which("smartpy")
    if found:
        return [found]
    return [sys.executable, "-m", "smartpy"]


def command_line(cmd: list[str]) -> str:
    return " ".join(shlex.quote(part) for part in cmd)


def environment_label() -> str:
    if os.path.isdir("/data/data/com.termux/files/usr"):
        return "android-termux"
    system = platform.system().lower() or "unknown"
    return system


def write_report(report: dict, json_path: str | None) -> None:
    if json_path:
        destination = Path(json_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        print(f"\nJSON written to {destination}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=15)
    parser.add_argument("--json", dest="json_path", default=None)
    parser.add_argument(
        "--smartpy",
        default=None,
        help="SmartPy command to benchmark (default: SMARTPY_BIN, PATH, or python -m smartpy)",
    )
    parser.add_argument(
        "--monty",
        default=None,
        help="monty-native binary (default: SMARTPY_TEST_MONTY or PATH)",
    )
    parser.add_argument(
        "--python",
        default=None,
        help="CPython interpreter (default: the interpreter running this script)",
    )
    args = parser.parse_args()
    runs = max(1, args.runs)

    smartpy_cmd = resolve_smartpy(args.smartpy)
    python_bin = args.python or sys.executable
    monty_bin = (
        os.path.abspath(args.monty)
        if args.monty
        else find_monty()
    )
    if monty_bin and not (os.path.isfile(monty_bin) and os.access(monty_bin, os.X_OK)):
        monty_bin = None

    work = Path(tempfile.mkdtemp(prefix="smartpy-bench-"))
    try:
        monty_script = work / "monty_workload.py"
        cpython_script = work / "cpython_workload.py"
        monty_script.write_text(MONTY_SCRIPT, encoding="utf-8")
        cpython_script.write_text(CPYTHON_SCRIPT, encoding="utf-8")

        unavailable: dict[str, str] = {}
        if monty_bin is None:
            unavailable["monty"] = "monty-native binary not found on this machine"

        commands: dict[str, list[str]] = {}
        if monty_bin:
            commands["startup: monty-native --version"] = [monty_bin, "--version"]
        commands["startup: python3 --version"] = [python_bin, "--version"]
        commands["startup: smartpy --version"] = [*smartpy_cmd, "--version"]
        commands["startup: smartpy --help"] = [*smartpy_cmd, "--help"]
        commands["startup: smartpy --info"] = [*smartpy_cmd, "--info"]
        commands["analysis: smartpy --check --json (cached)"] = [
            *smartpy_cmd,
            "--check",
            "--json",
            str(monty_script),
        ]
        commands["analysis: smartpy --check --json --no-cache"] = [
            *smartpy_cmd,
            "--check",
            "--json",
            "--no-cache",
            str(monty_script),
        ]
        if monty_bin:
            commands["monty workload: direct monty-native"] = [monty_bin, str(monty_script)]
            commands["monty workload: smartpy AUTO"] = [*smartpy_cmd, str(monty_script)]
            commands["monty workload: direct python3"] = [python_bin, str(monty_script)]
        commands["cpython workload: direct python3"] = [python_bin, str(cpython_script)]
        commands["cpython workload: smartpy --runtime cpython"] = [
            *smartpy_cmd,
            "--runtime",
            "cpython",
            str(cpython_script),
        ]
        commands["cpython workload: smartpy AUTO fallback"] = [
            *smartpy_cmd,
            "--allow-cpython-fallback",
            str(cpython_script),
        ]

        # Warm the analysis cache and prove routing choices before timing.
        probes = [
            [*smartpy_cmd, "--check", "--json", str(monty_script)],
            [*smartpy_cmd, "--check", "--json", str(cpython_script)],
            [*smartpy_cmd, "--allow-cpython-fallback", str(cpython_script)],
        ]
        if monty_bin:
            probes.append([*smartpy_cmd, str(monty_script)])
        for probe_cmd in probes:
            subprocess.run(
                probe_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False
            )

        def probe_json(cmd: list[str]) -> dict:
            proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
            return json.loads(proc.stdout)

        check_monty = probe_json(
            [*smartpy_cmd, "--check", "--json", str(monty_script)]
        )
        check_cpython = probe_json(
            [*smartpy_cmd, "--check", "--json", str(cpython_script)]
        )

        timings: dict[str, dict[str, float]] = {}
        for label, cmd in commands.items():
            try:
                timings[label] = time_command(cmd, runs)
            except (OSError, RuntimeError) as exc:
                unavailable[label] = str(exc)

        memory_commands: dict[str, list[str]] = {
            "startup: smartpy --version": [*smartpy_cmd, "--version"],
            "startup: smartpy --info": [*smartpy_cmd, "--info"],
            "cpython workload: direct python3": [python_bin, str(cpython_script)],
            "cpython workload: smartpy --runtime cpython": [
                *smartpy_cmd,
                "--runtime",
                "cpython",
                str(cpython_script),
            ],
            "cpython workload: smartpy AUTO fallback": [
                *smartpy_cmd,
                "--allow-cpython-fallback",
                str(cpython_script),
            ],
        }
        if monty_bin:
            memory_commands["monty workload: direct monty-native"] = [
                monty_bin,
                str(monty_script),
            ]
            memory_commands["monty workload: smartpy AUTO"] = [
                *smartpy_cmd,
                str(monty_script),
            ]
        memory: dict[str, dict[str, object]] = {}
        for label, cmd in memory_commands.items():
            if label in timings:
                memory[label] = peak_rss_kb(python_bin, cmd)

        overhead: dict[str, float | None] = {}
        try:
            overhead["monty_routing_overhead_ms"] = (
                timings["monty workload: smartpy AUTO"]["median_ms"]
                - timings["monty workload: direct monty-native"]["median_ms"]
            )
        except KeyError:
            overhead["monty_routing_overhead_ms"] = None
        try:
            overhead["cpython_routing_overhead_ms"] = (
                timings["cpython workload: smartpy AUTO fallback"]["median_ms"]
                - timings["cpython workload: direct python3"]["median_ms"]
            )
        except KeyError:
            overhead["cpython_routing_overhead_ms"] = None
        try:
            overhead["cpython_explicit_overhead_ms"] = (
                timings["cpython workload: smartpy --runtime cpython"]["median_ms"]
                - timings["cpython workload: direct python3"]["median_ms"]
            )
        except KeyError:
            overhead["cpython_explicit_overhead_ms"] = None
        try:
            overhead["analysis_cache_saved_ms"] = (
                timings["analysis: smartpy --check --json --no-cache"]["median_ms"]
                - timings["analysis: smartpy --check --json (cached)"]["median_ms"]
            )
        except KeyError:
            overhead["analysis_cache_saved_ms"] = None

        env_label = environment_label()
        report = {
            "environment": env_label,
            "platform": {
                "system": platform.system(),
                "release": platform.release(),
                "machine": platform.machine(),
                "python_version": platform.python_version(),
                "python_implementation": platform.python_implementation(),
            },
            "timestamp_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(),
            "runs": runs,
            "rss_note": "ru_maxrss from wait4/getrusage, reported as maxrss_kb (Linux/Android KiB)",
            "smartpy_command": command_line(smartpy_cmd),
            "monty": monty_bin,
            "python": python_bin,
            "commands": {label: command_line(cmd) for label, cmd in commands.items()},
            "routing_probe": {
                "monty_workload_recommended": check_monty["recommended_runtime"],
                "monty_workload_compatible": check_monty["monty_compatible"],
                "cpython_workload_recommended": check_cpython["recommended_runtime"],
                "cpython_workload_compatible": check_cpython["monty_compatible"],
            },
            "timings": timings,
            "memory": memory,
            "overhead": overhead,
            "unavailable": unavailable,
        }

        print(
            f"SmartPy benchmark (environment={env_label}, runs={runs}, times in ms: "
            "median / mean / stdev / CV% / p95 / min / max)"
        )
        print(f"  smartpy: {command_line(smartpy_cmd)}")
        print(f"  python:  {python_bin}")
        print(f"  monty:   {monty_bin or 'unavailable'}")
        print(
            "  routing probe: monty workload ->",
            check_monty["recommended_runtime"],
            "| cpython workload ->",
            check_cpython["recommended_runtime"],
        )
        print()
        if timings:
            for label, stats in timings.items():
                print(
                    f"{label:<46} "
                    f"median={stats['median_ms']:8.2f}  mean={stats['mean_ms']:8.2f}  "
                    f"stdev={stats['stdev_ms']:6.2f}  cv={stats['cv_percent']:5.1f}%  "
                    f"p95={stats['p95_ms']:8.2f}  min={stats['min_ms']:8.2f}  "
                    f"max={stats['max_ms']:8.2f}"
                )
        print()
        print("Peak RSS (KB, runtime or router+child):")
        for label, info in memory.items():
            print(f"  {label:<44} {info}")
        print()
        print("Overhead (median differences):")
        for label, value in overhead.items():
            shown = "unavailable" if value is None else f"{value:8.2f} ms"
            print(f"  {label:<34} {shown}")
        if unavailable:
            print()
            print("Unavailable measurements (not fabricated):")
            for label, reason in unavailable.items():
                print(f"  {label}: {reason}")
        write_report(report, args.json_path)
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
