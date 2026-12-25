# SmartPy

SmartPy is a lightweight hybrid Python runtime router. It runs a script on the
official [Pydantic Monty](https://github.com/pydantic/monty) native binary when
the code is statically verified against a pinned Monty capability database, and
otherwise falls back to the existing CPython interpreter under an explicit
security policy.

- **Primary runtime:** official `monty-native` (Rust), pinned to
  `monty-runtime 1.8.0-beta.2` (commit
  `39a02a1feb657ce151dd52afa4f00441f44164ac`). SmartPy uses the unmodified
  upstream binary; it does not download or build Monty.
- **Fallback runtime:** the CPython already installed on the machine, with all
  packages, libraries and configuration left untouched.
- **No mandatory third-party dependencies:** the router uses only the Python
  standard library. Python 3.10+ is required.
- **No WASM, npm, Bun, PyPI runtime dependency or Pyodide.**

> Status: Android/Termux ARM64 validation is performed locally on a real Termux
> device. GitHub-hosted Actions run Ubuntu checks and benchmarks only. The
> optional Android workflow requires a self-hosted Termux runner and has not
> been executed in GitHub Actions because no such runner is configured; Ubuntu
> results are not presented as Android validation.

## How routing works

1. SmartPy reads `config.json` and the checksummed compatibility database.
2. In AUTO mode it parses the script with Python's `ast` module and checks:
   - AST node allow/deny lists (unknown nodes are unsupported);
   - imports against the verified Monty module list;
   - module members against a verified member allowlist (unknown members and
     verified divergences are unsupported);
   - builtins, dynamic code execution, class/comprehension/dataclass rules,
     CLI limitations, and filesystem access.
3. Filesystem use requires an explicit Monty mount (`-m/--mount`). Without one,
   such code is not Monty-compatible. Script arguments and stdin (`-`) always
   require CPython because Monty's CLI does not support them.
4. Compatible code runs once on `monty-native`. Incompatible code never runs on
   Monty; the CPython fallback policy decides whether CPython may run it.
5. A Monty runtime error is returned as-is and is never retried on CPython.
   Syntax errors in AUTO follow the CPython fallback policy; forced Monty reports
   them before execution.

### Fallback policy

`~/.local/share/smartpy/config.json` (all keys optional):

```json
{
  "fallback_policy": "ask",
  "trusted_paths": [],
  "monty_path": "/data/data/com.termux/files/usr/bin/monty-native",
  "cpython_path": "/data/data/com.termux/files/usr/bin/python3",
  "cache_enabled": true,
  "cache_max_entries": 256
}
```

- `ask` (default): automatic fallback is allowed for paths inside
  `trusted_paths` (resolved with `realpath`, so symlinks cannot escape a trusted
  directory), via interactive confirmation when stdin and stderr are TTYs, or
  with `--allow-cpython-fallback`. Non-interactive sessions otherwise refuse
  with exit code 77.
- `deny`: automatic fallback is refused; `--allow-cpython-fallback` still
  authorizes that single invocation. Trusted paths do not override `deny`.
- `allow`: automatic fallback is allowed.
- `--runtime cpython` is an explicit user choice and does not require fallback
  authorization. Every CPython selection prints a notice on stderr.
- `-m/--mount` is Monty-only. It is refused when CPython would be selected and
  in `--runtime cpython`; it is never silently ignored.

## Usage

```text
smartpy [SMARTPY OPTIONS] [--] SCRIPT [ARGS...]
smartpy [SMARTPY OPTIONS] -c CODE [ARGS...]
smartpy --check [SMARTPY OPTIONS] SCRIPT|- [ARGS...]
smartpy --info [--json]
smartpy --help
```

Common options:

| Option | Meaning |
| --- | --- |
| `--runtime auto\|monty\|cpython` | Select runtime mode (default `auto`) |
| `--check` | Analyze compatibility only; never execute code |
| `--json` | JSON output for `--check` or `--info` |
| `--allow-cpython-fallback` | Authorize automatic CPython fallback for this run |
| `-m, --mount SPEC` | Monty mount: `/host::/virtual[::ro\|rw\|overlay[::bytes]]` |
| `--timeout SECONDS` | Terminate the runtime and exit 124 |
| `--no-cache` | Bypass reading and writing the analysis cache |
| `--info` | Show paths, versions, policy and cache status |
| `--version`, `--help` | Version / help |

Exit codes: the selected runtime's own exit code on execution; `2` usage,
forced-Monty syntax/pre-execution errors or mount conflicts; `77` CPython
fallback refused; `78` invalid config or compatibility database; `124` timeout;
`126` runtime not executable; `127` runtime missing; `130` interrupted;
`1` forced-Monty incompatibility.

## Install on Termux (Android ARM64)

Prerequisites: Termux Python 3.10+, and the official unmodified Pydantic
`monty-native` Android ARM64 binary available as `monty-native` in `PATH` (or
passed with `SMARTPY_MONTY=/path/to/monty-native`). SmartPy never downloads
binaries, never recompiles Monty, and never modifies CPython, pip, Monty Native,
Bun, or installed packages.

```sh
git clone https://github.com/ClayBun/smartpy.git
cd smartpy
sh install.sh --dry-run   # optional: show what would happen
sh install.sh
```

The installer validates:

- Python 3.10+ is available;
- `compatibility/modules.json` parses and its `content_sha256` matches;
- the Monty binary is executable and its `--version` matches the verified
  database version;
- the target home (default `~/.local/share/smartpy`) is empty or already a
  SmartPy home, preserving an existing `config.json`;
- an existing launcher is a SmartPy launcher (a foreign file is never
  overwritten).

It installs the Python package, database, uninstaller and config into
`~/.local/share/smartpy`, and a `-S` Python launcher at
`$PREFIX/bin/smartpy` (or `~/.local/bin/smartpy` outside Termux). For isolated
tests, `SMARTPY_HOME`, `SMARTPY_BIN_DIR`, `SMARTPY_PYTHON` and `SMARTPY_MONTY`
override the defaults.

### Rollback / uninstall

```sh
sh ~/.local/share/smartpy/uninstall.sh --dry-run
sh ~/.local/share/smartpy/uninstall.sh
```

The uninstaller refuses dangerous homes (`/`, `$HOME`, empty paths), refuses to
remove a foreign launcher, and removes only SmartPy's launcher and SmartPy home.
Python, pip, Monty Native, Bun and user packages are untouched. To roll back to
a previous SmartPy checkout, reinstall from that checkout with `sh install.sh`;
an existing `config.json` is preserved.

## pip installation

```sh
pip install .
```

This installs the `smartpy` console script and the compatibility database under
`share/smartpy/modules.json` (resolved relative to `sys.prefix`). `pip` is only
an optional installation tool; SmartPy never requires it at runtime. The pip
install does not create a user config; defaults are used (`fallback_policy=ask`),
or you can create `~/.local/share/smartpy/config.json` explicitly.

## Compatibility database

`compatibility/modules.json` is the source of truth. It contains:

- the pinned Monty version and source commit;
- supported and known-unsupported modules, unsupported builtins and dynamic
  code builtins;
- syntax allow/reject AST node lists;
- `allowed_members` per supported module;
- verified unsupported/divergent members;
- filesystem module/call lists requiring a mount;
- `content_sha256`, a canonical checksum verified at every startup.

Unknown modules, members, or AST nodes are conservatively unsupported. Editing
the database requires recomputing `content_sha256` (canonical JSON with sorted
keys and `separators=(",", ":")`, excluding `content_sha256`), and changing it
invalidates old cache entries automatically.

## Cache

The analysis cache lives in `~/.local/share/smartpy/cache/analysis/` and stores
analysis metadata only (never executable code or runtime results). Keys include
analyzer version, compatibility database SHA-256, mount flag and script bytes.
Writes are atomic (`os.replace` of a `0600` temp file), entries carry a payload
checksum, and reads validate schema, key, analyzer version, DB hash, Monty
version/commit and internal consistency before trusting a result. Invalid or
stale entries are ignored and recomputed. `--no-cache` neither reads nor writes
the cache, and `cache_max_entries` pruning only considers `.json` entries.

## Development and tests

The test suite uses only the standard library:

```sh
python3 -m unittest discover -s tests -v
python3 benchmarks/benchmark.py --runs 15 --json /tmp/smartpy-bench.json
```

- The suite exercises database integrity, analyzer conservatism, fallback
  policies, mount restrictions, cache validation/pruning/tampering, process
  behavior (arguments, stdin, env, cwd, exit codes, timeout, SIGINT, no shell),
  installer/uninstaller safety in temporary directories, and router routing
  using a fake Monty wrapper. Real Monty integration tests run only when a
  `monty-native` binary whose version matches the database is available; they
  are skipped otherwise (for example on Ubuntu CI).
- `tests/support.py` can run against an installed launcher with
  `SMARTPY_BIN=/path/to/smartpy`.
- GitHub Actions (`.github/workflows/ci.yml`) runs ruff lint/format, compile and
  import checks, the test suite across CPython 3.10–3.14, a `pip install .`
  package check, and an informational Ubuntu benchmark artifact. No fixed
  performance thresholds are enforced.
- `.github/workflows/android.yml` is an optional manual self-hosted Termux
  workflow. It is not run on GitHub-hosted runners; Android validation reported
  for this project comes from a real Termux ARM64 device, not from Ubuntu CI.

## Benchmarks

`benchmarks/benchmark.py` compares direct `monty-native`, direct `python3`,
SmartPy AUTO→Monty, SmartPy AUTO fallback→CPython, explicit CPython, and cached
vs uncached `--check`. It reports median/mean/min/max/p95/stdev/CV, routing
overheads and peak RSS (`ru_maxrss`), plus platform metadata and the exact
smartpy command used. Missing Monty measurements are reported as unavailable,
never fabricated. Uncommitted local runs are ignored; recorded results live in
`benchmarks/results/` with separate Android and Ubuntu files.

- `benchmarks/results/android-before-refactor.json`: baseline on Termux Android
  ARM64 before the modular refactor (audit baseline).
- `benchmarks/results/android-after-refactor.json`: Termux Android ARM64 after
  the modular refactor (measured on the same device; see file for spread).
- Ubuntu benchmark reports are attached to each GitHub Actions run as artifacts
  (`benchmark-ubuntu-python-3.12`) and are not comparable to Android numbers.

No performance claims are made beyond the measured numbers in those reports;
Android timings in particular vary between runs due to device load/thermal
state, so ranges are reported alongside medians.

## Repository layout

```text
smartpy/                 Python package (standard library only)
  __init__.py            version, exit codes, lazy stdlib imports
  router.py              CLI, policy, process runner
  analyzer.py            conservative AST analyzer
  compatibility.py       config + checksummed database loader
  cache.py               analysis cache key/validation/atomic write/pruning
compatibility/modules.json   verified Monty capability database
tests/                   portable standard-library unittest suite + fixtures
benchmarks/              benchmark harness + recorded results
.github/workflows/       Ubuntu CI and optional self-hosted Android workflow
install.sh, uninstall.sh Termux/Unix installer and safe uninstaller
pyproject.toml           pip packaging (console script + data file)
README.md, LICENSE       documentation and MIT license
```

## License

MIT — see [LICENSE](LICENSE).
