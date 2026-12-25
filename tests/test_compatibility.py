"""Compatibility database, analyzer and real Monty capability tests."""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from support import (  # noqa: E402
    COMPAT_DB,
    CPYTHON_NOTICE,
    MONTY_AVAILABLE,
    MONTY_EXPECTED_VERSION,
    REAL_MONTY,
    REPO_ROOT,
    SmartPyBase,
    parseable_as_python,
    python_at_least,
    require_monty,
)


class TestCompatibilityDatabase(SmartPyBase):
    def test_database_integrity_unknown_policy_and_allowlist(self) -> None:
        db = json.loads(COMPAT_DB.read_text(encoding="utf-8"))
        self.assertEqual(db["schema_version"], 1)
        self.assertEqual(db["unknown_policy"], "unsupported")
        self.assertEqual(db["monty"]["version"], MONTY_EXPECTED_VERSION)
        self.assertEqual(
            db["monty"]["source_commit"], "39a02a1feb657ce151dd52afa4f00441f44164ac"
        )
        body = {key: value for key, value in db.items() if key != "content_sha256"}
        canonical = hashlib.sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        self.assertEqual(db["content_sha256"], canonical)

        self.assertIn("json", db["supported_modules"])
        self.assertIn("asyncio", db["supported_modules"])
        self.assertNotIn("numpy", db["supported_modules"])
        self.assertNotIn("subprocess", db["supported_modules"])
        self.assertEqual(db["syntax"]["rejected_ast_nodes"]["AsyncWith"], "async_with_unsupported")
        self.assertEqual(db["dataclass_allowed_kwargs"], ["eq", "frozen"])

        allowed_members = db["allowed_members"]
        self.assertIsInstance(allowed_members, dict)
        for module in db["supported_modules"]:
            self.assertIn(module, allowed_members)
            self.assertIsInstance(allowed_members[module], list)
        self.assertIn("dumps", allowed_members["json"])
        self.assertNotIn("JSONEncoder", allowed_members["json"])
        self.assertIn("sqrt", allowed_members["math"])
        self.assertNotIn("definitely_missing", allowed_members["math"])
        self.assertIn("Path", allowed_members["pathlib"])
        self.assertNotIn("PurePosixPath", allowed_members["pathlib"])

        if MONTY_AVAILABLE:
            import subprocess

            result = subprocess.run(
                [REAL_MONTY, "--version"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout.strip(), db["monty"]["version"])
        else:
            self.skipTest("real monty-native binary not available for version check")

    def test_loader_rejects_tampered_database(self) -> None:
        from smartpy import ConfigError
        from smartpy.compatibility import load_compatibility

        home = self.make_home()
        bad = json.loads((home / "compatibility.json").read_text(encoding="utf-8"))
        bad["supported_modules"].append("evil_module")
        (home / "compatibility.json").write_text(json.dumps(bad), encoding="utf-8")
        old_home = os.environ.get("SMARTPY_HOME")
        os.environ["SMARTPY_HOME"] = str(home)
        try:
            with self.assertRaises(ConfigError) as ctx:
                load_compatibility(str(home))
            self.assertIn("integrity check failed", str(ctx.exception))
        finally:
            if old_home is None:
                os.environ.pop("SMARTPY_HOME", None)
            else:
                os.environ["SMARTPY_HOME"] = old_home


class TestAnalyzer(SmartPyBase):
    def test_analyzer_conservative_rules(self) -> None:
        cases = {
            "unknown module": ("import requests\nprint(1)", ["unsupported_import"]),
            "dynamic import": ("__import__('json')", ["unsupported_builtin"]),
            "unsupported stdlib": ("import subprocess\nprint(1)", ["unsupported_import"]),
            "unknown future/star import": (
                "from math import *\nprint(sqrt(4))",
                ["star_import_unresolved"],
            ),
            "dynamic eval": ("eval('1 + 1')", ["dynamic_code_execution"]),
            "input builtin": ("input()", ["unsupported_builtin"]),
            "user exception subclass": (
                "class MyError(Exception):\n    pass",
                ["class_base_unsupported"],
            ),
            "native subclass": (
                "class MyList(list):\n    pass",
                ["class_base_unsupported"],
            ),
            "async with": (
                "async def f():\n    async with x:\n        pass",
                ["async_with_unsupported"],
            ),
            "async for": (
                "async def f():\n    async for x in y:\n        pass",
                ["async_for_unsupported"],
            ),
            "async comprehension": (
                "async def f():\n    return [x async for x in y]",
                ["async_comprehension_unsupported"],
            ),
            "async generator": (
                "async def f():\n    yield 1",
                ["async_generator_unsupported"],
            ),
            "type alias": ("type X = int\nprint(X)", ["type_alias_unsupported"]),
            "except star": (
                "try:\n    pass\nexcept* Exception:\n    pass",
                ["exception_groups_unsupported"],
            ),
            "tstring": ("x = 1\nprint(t'hi {x}')", ["tstrings_unsupported"]),
            "comprehension target": (
                "print([i for obj.x in [1]])",
                ["comprehension_target_unsupported"],
            ),
            "dataclass order": (
                "from dataclasses import dataclass\n@dataclass(order=True)\nclass P:\n    x: int",
                ["dataclass_option_unsupported"],
            ),
            "pydantic BaseModel": (
                "from pydantic import BaseModel\nclass M(BaseModel):\n    x: int",
                ["unsupported_member"],
            ),
            "pydantic Field": ("from pydantic import Field", ["unsupported_member"]),
            "pathlib PurePosixPath": (
                "from pathlib import PurePosixPath\nprint(PurePosixPath('/a').name)",
                ["unsupported_member"],
            ),
            "sys platform": ("import sys\nprint(sys.platform)", ["monty_semantic_divergence"]),
            "sys argv": ("import sys\nprint(sys.argv)", ["monty_semantic_divergence"]),
            "sys stdout": (
                "import sys\nprint('x', file=sys.stderr)",
                ["monty_semantic_divergence"],
            ),
            "fs alias via attribute": (
                "import os\nf = os.path.exists\nprint(f('/etc/passwd'))",
                ["filesystem_requires_mount"],
            ),
            "asyncio wait_for": (
                "import asyncio\nprint(asyncio.wait_for)",
                ["unsupported_member"],
            ),
            "json JSONEncoder": (
                "import json\nprint(json.JSONEncoder)",
                ["unsupported_member"],
            ),
            "os getenv": ("import os\nprint(os.getenv('HOME'))", ["unsupported_member"]),
            "open without mount": ("open('/etc/passwd').read()", ["filesystem_requires_mount"]),
            "pathlib without mount": (
                "from pathlib import Path\nprint(Path('.').name)",
                ["filesystem_requires_mount"],
            ),
            "class expression base": (
                "class C((object if True else object)):\n    pass",
                ["class_base_unsupported"],
            ),
            "unknown module member attribute": (
                "import json\nprint(json.totally_missing)",
                ["unsupported_member"],
            ),
            "unknown module member import": (
                "from math import definitely_missing",
                ["unsupported_member"],
            ),
            "unknown submodule member": (
                "import os.path\nprint(os.path.not_a_real_function('/x'))",
                ["unsupported_member"],
            ),
        }
        for name, (code, expected_codes) in cases.items():
            with self.subTest(name=name):
                result = self.check_json(code=code)
                self.assertFalse(result["monty_compatible"], result)
                self.assertEqual(result["recommended_runtime"], "cpython")
                codes = {reason["code"] for reason in result["reasons"]}
                if parseable_as_python(code):
                    for expected in expected_codes:
                        self.assertIn(expected, codes, result["reasons"])
                else:
                    # Syntax introduced after the running CPython version is
                    # a parse error here, which must also stay non-Monty.
                    self.assertIn("syntax_error", codes, result["reasons"])

    def test_verified_compatible_constructs(self) -> None:
        compatible = {
            "math": "import math\nprint(math.sqrt(16))",
            "datetime": "from datetime import date\nprint(date(2024, 1, 2).isoformat())",
            "decimal": "from decimal import Decimal\nprint(Decimal('0.1') + Decimal('0.2'))",
            "collections": (
                "from collections import deque, Counter\n"
                "print(list(deque([1, 2])), Counter('aab'))"
            ),
            "functools": (
                "from functools import lru_cache\n@lru_cache(None)\ndef f(x): return x\nprint(f(3))"
            ),
            "json_scalar": "import json\nprint(json.dumps({'ok': True}))",
            "regex": "import re\nprint(re.sub('a', 'b', 'aab'))",
            "metaclass": (
                "class M(type):\n"
                "    def __new__(mcs, name, bases, ns):\n"
                "        return super().__new__(mcs, name, bases, ns)\n"
                "class C(metaclass=M):\n    pass\nprint(type(C).__name__)"
            ),
            "fstring": "x = 3.14159\nprint(f'{x=:.2f}')",
            "asyncio_basic": (
                "import asyncio\n"
                "async def main():\n    await asyncio.sleep(0)\n"
                "asyncio.run(main())"
            ),
            "dataclass_field": (
                "from dataclasses import dataclass, field\n"
                "@dataclass\nclass C:\n    items: list = field(default_factory=list)"
            ),
        }
        if python_at_least(3, 12):
            compatible["generic_class"] = "class Box[T]:\n    pass\nprint(Box.__name__)"
        for name, code in compatible.items():
            with self.subTest(name=name):
                result = self.check_json(code=code)
                self.assertTrue(result["monty_compatible"], result)

    def test_unknown_members_are_not_assumed_compatible(self) -> None:
        for code in (
            "import json\nprint(json.totally_missing)",
            "from math import definitely_missing",
            "import collections\nprint(collections.NotARealThing)",
        ):
            with self.subTest(code=code):
                result = self.check_json(code=code)
                self.assertFalse(result["monty_compatible"], result)
                self.assertIn(
                    "unsupported_member",
                    {reason["code"] for reason in result["reasons"]},
                )

    def test_check_does_not_execute(self) -> None:
        marker = self.tmp / "check-marker"
        script = self.write_script(
            "side_effect.py",
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\nprint('ran')\n",
        )
        result = self.run_smartpy(["--check", str(script)])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("monty_compatible:", result.stdout)
        self.assertFalse(marker.exists())
        result_json = self.check_json(script=script)
        self.assertIn("reasons", result_json)
        self.assertFalse(marker.exists())


@require_monty
class TestMontyCapabilities(SmartPyBase):
    def test_monty_compatible_scripts_run_on_native_monty(self) -> None:
        cases = {
            "arithmetic": (
                "print('arith', 2 + 3 * 4, 17 // 5, 17 % 5, 2 ** 8)",
                "arith 14 3 2 256",
            ),
            "variables": (
                "x = 10\nx += 5\na, b = (3, 4)\nprint('vars', x, a + b)",
                "vars 15 7",
            ),
            "functions": (
                "def fib(n):\n    return n if n < 2 else fib(n - 1) + fib(n - 2)\nprint('func', fib(10))",
                "func 55",
            ),
            "classes": (
                "class Point:\n"
                "    count = 2\n"
                "    def __init__(self, x, y):\n"
                "        self.x, self.y = x, y\n"
                "    def dist2(self):\n"
                "        return self.x * self.x + self.y * self.y\n"
                "    def __repr__(self):\n"
                "        return f'Point({self.x}, {self.y})'\n"
                "class P3(Point):\n"
                "    def z(self):\n"
                "        return self.count\n"
                "p = P3(3, 4)\n"
                "print('class', p, p.dist2(), p.z(), isinstance(p, Point))",
                "class Point(3, 4) 25 2 True",
            ),
            "collections": (
                "items = [3, 1, 2]\nitems.sort()\nitems.append(4)\n"
                "d = {'b': 2, 'a': 1}\n"
                "print('collections', items, d.get('a'), list(d.items()), "
                "(1, 2) + (3,), {1, 2} | {2, 3})",
                "collections [1, 2, 3, 4] 1 [('b', 2), ('a', 1)] (1, 2, 3) {1, 2, 3}",
            ),
            "json": (
                "import json\n"
                "raw = json.dumps({'a': [1, 2]}, sort_keys=True)\n"
                "print('json', raw, json.loads(raw)['a'][1])",
                'json {"a": [1, 2]} 2',
            ),
            "comprehensions": (
                "print('comp', [x * x for x in range(5)], "
                "{x: x + 1 for x in range(3)}, {x for x in [1, 1, 2]}, "
                "sum(x for x in range(4)))",
                "comp [0, 1, 4, 9, 16] {0: 1, 1: 2, 2: 3} {1, 2} 6",
            ),
            "exceptions": (
                "try:\n"
                "    1 / 0\n"
                "except ZeroDivisionError as exc:\n"
                "    print('except', type(exc).__name__, str(exc))\n"
                "else:\n"
                "    print('wrong')\n"
                "finally:\n"
                "    print('finally')",
                "except ZeroDivisionError division by zero\nfinally",
            ),
            "async": (
                "import asyncio\n"
                "async def double(x):\n"
                "    await asyncio.sleep(0)\n"
                "    return x * 2\n"
                "async def main():\n"
                "    values = await asyncio.gather(double(2), double(3))\n"
                "    print('async', values)\n"
                "asyncio.run(main())",
                "async [4, 6]",
            ),
            "generators_match": (
                "def gen():\n    yield 1\n    yield from [2, 3]\n"
                "match 2:\n    case 2:\n        print('match', list(gen()))\n"
                "    case _:\n        print('no')",
                "match [1, 2, 3]",
            ),
            "dataclass_pep695": (
                "from dataclasses import dataclass\n"
                "@dataclass\n"
                "class P:\n    x: int\n    y: int = 0\n"
                "def ident[T](x: T) -> T:\n    return x\n"
                "print('advanced', P(1), ident('ok'))",
                "advanced P(x=1, y=0) ok",
            ),
        }
        for name, (code, expected) in cases.items():
            with self.subTest(name=name):
                script = self.write_script(f"{name}.py", code + "\n")
                checked = self.check_json(script=script)
                self.assertTrue(checked["monty_compatible"], checked)
                self.assertEqual(checked["recommended_runtime"], "monty")
                result = self.run_smartpy([str(script)])
                self.assertEqual(result.returncode, 0, f"{result.stdout}\n{result.stderr}")
                self.assertIn(expected, result.stdout)
                self.assertNotIn(CPYTHON_NOTICE, result.stderr)

    def test_fixture_monty_script_runs_on_native_monty(self) -> None:
        script = REPO_ROOT / "tests" / "fixtures" / "monty_fib.py"
        checked = self.check_json(script=script)
        self.assertTrue(checked["monty_compatible"], checked)
        result = self.run_smartpy([str(script)])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("smartpy-fixture 34 88", result.stdout)
        self.assertNotIn(CPYTHON_NOTICE, result.stderr)
