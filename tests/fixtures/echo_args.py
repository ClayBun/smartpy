"""Echo argv/cwd/env for process-behavior tests (routes to CPython)."""

import os
import sys

print("argv", sys.argv[1:])
print("cwd", os.getcwd())
print("env", os.environ.get("SMARTPY_TEST_ENV"))
print("errline", file=sys.stderr)
sys.exit(int(os.environ.get("SMARTPY_TEST_EXIT", "7")))
