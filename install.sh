#!/usr/bin/env sh
# SmartPy installer for Termux (Android ARM64) and Linux.
#
# Installs SmartPy into ~/.local/share/smartpy and a single launcher in
# $PREFIX/bin/smartpy (or ~/.local/bin/smartpy outside Termux). It never
# modifies CPython, pip, Monty Native, Bun, or user packages.
#
# Environment overrides (also used by tests):
#   SMARTPY_HOME     install/data directory (default: ~/.local/share/smartpy)
#   SMARTPY_BIN_DIR  launcher directory (default: $PREFIX/bin or ~/.local/bin)
#   SMARTPY_PYTHON   Python >= 3.10 interpreter (default: python3 from PATH)
#   SMARTPY_MONTY    verified Monty Native binary (default: monty-native)
#   PREFIX           Termux/system prefix
#
# Usage:
#   sh install.sh [--dry-run]

set -eu

dry_run=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --dry-run)
      dry_run=1
      ;;
    -h|--help)
      sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "install.sh: unknown option: $1" >&2
      echo "usage: sh install.sh [--dry-run]" >&2
      exit 2
      ;;
  esac
  shift
done

die() {
  echo "smartpy install: $*" >&2
  exit 1
}

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
smartpy_home=${SMARTPY_HOME:-${HOME}/.local/share/smartpy}

if [ -n "${SMARTPY_BIN_DIR:-}" ]; then
  bin_dir=$SMARTPY_BIN_DIR
else
  if [ -n "${PREFIX:-}" ]; then
    prefix=$PREFIX
  elif [ -d /data/data/com.termux/files/usr ]; then
    prefix=/data/data/com.termux/files/usr
  else
    prefix=${HOME}/.local
  fi
  bin_dir=$prefix/bin
fi
launcher=$bin_dir/smartpy

python_bin=${SMARTPY_PYTHON:-}
if [ -z "$python_bin" ]; then
  python_bin=$(command -v python3 || true)
fi
[ -n "$python_bin" ] || die "python3 not found (Python 3.10+ is required)"
case "$python_bin" in
  /*) ;;
  *) python_bin=$(command -v "$python_bin" || true) ;;
esac
[ -n "$python_bin" ] && [ -x "$python_bin" ] || die "Python interpreter is not executable: ${python_bin:-missing}"

"$python_bin" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' \
  || die "Python 3.10 or newer is required"

# Validate the source compatibility database (schema + content checksum).
expected_monty_version=$(
  "$python_bin" -c \
    'import sys; sys.path.insert(0, sys.argv[1]); from smartpy.compatibility import load_compatibility; db = load_compatibility(sys.argv[2], sys.argv[3]); print(db["monty"]["version"])' \
    "$script_dir" "$smartpy_home" "$script_dir/compatibility/modules.json"
) || die "cannot validate compatibility/modules.json"
[ -n "$expected_monty_version" ] || die "compatibility database has no Monty version"

monty_bin=${SMARTPY_MONTY:-}
if [ -z "$monty_bin" ]; then
  monty_bin=$(command -v monty-native || true)
fi
[ -n "$monty_bin" ] || die "Monty Native (monty-native) not found; install it first or set SMARTPY_MONTY"
case "$monty_bin" in
  /*) ;;
  *) monty_bin=$(command -v "$monty_bin" || true) ;;
esac
[ -n "$monty_bin" ] && [ -f "$monty_bin" ] || die "Monty Native binary not found: ${monty_bin:-missing}"
[ -x "$monty_bin" ] || die "Monty Native binary is not executable: $monty_bin"
monty_version=$("$monty_bin" --version 2>/dev/null | head -n 1 | tr -d '\r')
[ "$monty_version" = "$expected_monty_version" ] \
  || die "Monty Native version mismatch: expected '$expected_monty_version', got '$monty_version'"

if [ -e "$smartpy_home" ] && [ ! -d "$smartpy_home" ]; then
  die "SMARTPY_HOME is not a directory: $smartpy_home"
fi
if [ -d "$smartpy_home" ] && [ -n "$(ls -A "$smartpy_home" 2>/dev/null || true)" ]; then
  if [ ! -f "$smartpy_home/router.py" ] \
    && [ ! -f "$smartpy_home/compatibility.json" ] \
    && [ ! -f "$smartpy_home/config.json" ] \
    && [ ! -d "$smartpy_home/smartpy" ]; then
    die "refusing to install into non-empty non-SmartPy directory: $smartpy_home"
  fi
fi

if [ -L "$launcher" ]; then
  :
elif [ -f "$launcher" ] && grep -q "SmartPy launcher" "$launcher" 2>/dev/null; then
  :
elif [ -e "$launcher" ]; then
  die "$launcher exists but is not a SmartPy launcher; refusing to overwrite"
fi

if [ "$dry_run" = 1 ]; then
  echo "would install SmartPy package into: $smartpy_home/smartpy"
  echo "would install compatibility database: $smartpy_home/compatibility.json"
  if [ -f "$smartpy_home/config.json" ]; then
    echo "would preserve existing config: $smartpy_home/config.json"
  else
    echo "would write default config: $smartpy_home/config.json"
  fi
  echo "would install launcher: $launcher"
  echo "python: $python_bin"
  echo "monty:  $monty_bin ($monty_version)"
  echo "dry run complete: nothing was installed"
  exit 0
fi

umask 022
mkdir -p "$smartpy_home/smartpy" "$bin_dir"
chmod 700 "$smartpy_home" 2>/dev/null || true

cp "$script_dir/smartpy/__init__.py" "$smartpy_home/smartpy/__init__.py"
cp "$script_dir/smartpy/__main__.py" "$smartpy_home/smartpy/__main__.py"
cp "$script_dir/smartpy/analyzer.py" "$smartpy_home/smartpy/analyzer.py"
cp "$script_dir/smartpy/cache.py" "$smartpy_home/smartpy/cache.py"
cp "$script_dir/smartpy/compatibility.py" "$smartpy_home/smartpy/compatibility.py"
cp "$script_dir/smartpy/router.py" "$smartpy_home/smartpy/router.py"
chmod 755 "$smartpy_home/smartpy"
chmod 644 "$smartpy_home/smartpy/"*.py

cp "$script_dir/compatibility/modules.json" "$smartpy_home/compatibility.json"
chmod 600 "$smartpy_home/compatibility.json"

config_created=0
if [ ! -f "$smartpy_home/config.json" ]; then
  "$python_bin" - "$smartpy_home/config.json" "$monty_bin" "$python_bin" <<'PY'
import json
import os
import sys

path, monty, cpython = sys.argv[1:4]
config = {
    "fallback_policy": "ask",
    "trusted_paths": [],
    "monty_path": os.path.normpath(os.path.abspath(monty)),
    "cpython_path": os.path.normpath(os.path.abspath(cpython)),
    "cache_enabled": True,
    "cache_max_entries": 256,
}
with open(path, "w", encoding="utf-8") as handle:
    json.dump(config, handle, indent=2)
    handle.write("\n")
PY
  chmod 600 "$smartpy_home/config.json"
  config_created=1
fi

cp "$script_dir/uninstall.sh" "$smartpy_home/uninstall.sh"
chmod 755 "$smartpy_home/uninstall.sh"

launcher_tmp="$bin_dir/.smartpy.tmp.$$"
"$python_bin" - "$launcher_tmp" "$python_bin" "$smartpy_home" <<'PY'
import sys

path, python, install_home = sys.argv[1:4]
content = f"""#!{python} -S
# SmartPy launcher - generated by install.sh
import os
import sys

INSTALL_HOME = {install_home!r}
if INSTALL_HOME not in sys.path:
    sys.path.insert(0, INSTALL_HOME)
from smartpy.router import main

raise SystemExit(main())
"""
with open(path, "w", encoding="utf-8") as handle:
    handle.write(content)
PY
chmod 755 "$launcher_tmp"
mv -f "$launcher_tmp" "$launcher"

echo "SmartPy installed."
echo "  launcher: $launcher"
echo "  home:     $smartpy_home"
echo "  python:   $python_bin"
echo "  monty:    $monty_bin ($monty_version)"
if [ "$config_created" = 0 ]; then
  echo "  config:   preserved existing $smartpy_home/config.json"
else
  echo "  config:   wrote default $smartpy_home/config.json (fallback_policy=ask)"
fi
echo "Python, pip, Monty Native, Bun, and user packages were not modified."
