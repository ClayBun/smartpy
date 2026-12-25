#!/usr/bin/env sh
# SmartPy uninstaller: removes ONLY the SmartPy launcher and SmartPy home.
# It never touches Python, pip, Monty Native, Bun, or user packages.
#
# Usage:
#   sh uninstall.sh [--dry-run]
#
# Environment overrides (used by tests):
#   SMARTPY_HOME     SmartPy data directory (default: ~/.local/share/smartpy)
#   SMARTPY_BIN      launcher path (default: $PREFIX/bin/smartpy or ~/.local/bin/smartpy)
#   SMARTPY_BIN_DIR  launcher directory when SMARTPY_BIN is unset
#   PREFIX           Termux/system prefix

set -eu

dry_run=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --dry-run)
      dry_run=1
      ;;
    -h|--help)
      sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "smartpy uninstall: unknown option: $1" >&2
      echo "usage: sh uninstall.sh [--dry-run]" >&2
      exit 2
      ;;
  esac
  shift
done

smartpy_home=${SMARTPY_HOME:-${HOME}/.local/share/smartpy}
if [ -n "${SMARTPY_BIN:-}" ]; then
  smartpy_bin=$SMARTPY_BIN
elif [ -n "${SMARTPY_BIN_DIR:-}" ]; then
  smartpy_bin=$SMARTPY_BIN_DIR/smartpy
else
  if [ -n "${PREFIX:-}" ]; then
    prefix=$PREFIX
  elif [ -d /data/data/com.termux/files/usr ]; then
    prefix=/data/data/com.termux/files/usr
  else
    prefix=${HOME}/.local
  fi
  smartpy_bin=$prefix/bin/smartpy
fi

# Refuse obviously dangerous targets.
case "$smartpy_home" in
  ""|"/"|"$HOME"|"$HOME/")
    echo "smartpy uninstall: refusing unsafe SMARTPY_HOME: $smartpy_home" >&2
    exit 1
    ;;
esac
if [ ! -f "$smartpy_home/compatibility.json" ] \
  || { [ ! -f "$smartpy_home/smartpy/router.py" ] && [ ! -f "$smartpy_home/router.py" ]; }; then
  echo "smartpy uninstall: $smartpy_home does not look like a SmartPy home; refusing" >&2
  exit 1
fi

remove_launcher=0
if [ -L "$smartpy_bin" ]; then
  remove_launcher=1
elif [ -f "$smartpy_bin" ] && grep -q "SmartPy launcher" "$smartpy_bin" 2>/dev/null; then
  remove_launcher=1
elif [ -e "$smartpy_bin" ]; then
  echo "smartpy uninstall: $smartpy_bin exists but is not a SmartPy launcher; refusing to remove it" >&2
  exit 1
fi

if [ "$remove_launcher" = 1 ]; then
  if [ "$dry_run" = 1 ]; then
    echo "would remove launcher: $smartpy_bin"
  else
    rm -f -- "$smartpy_bin"
    echo "removed launcher: $smartpy_bin"
  fi
else
  echo "launcher not present: $smartpy_bin"
fi

if [ "$dry_run" = 1 ]; then
  echo "would remove SmartPy home: $smartpy_home"
  echo "dry run complete: nothing was removed"
else
  rm -rf -- "$smartpy_home"
  echo "removed SmartPy home: $smartpy_home"
  echo "SmartPy uninstalled. Python, pip, Monty Native, and Bun were not modified."
fi
