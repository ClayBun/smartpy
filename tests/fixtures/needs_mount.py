"""Filesystem fixture: requires an explicit Monty mount to be Monty-compatible."""

from pathlib import Path

print("mount-fixture", Path("/data/a.txt").read_text().strip())
