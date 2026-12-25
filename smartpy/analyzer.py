"""Conservative static AST analyzer for the verified Monty subset.

Unknown AST nodes, modules, members, and dynamic code execution are always
treated as unsupported. The analyzer never executes user code.
"""
from __future__ import annotations

from . import ANALYZER_VERSION, Any, _get_ast

ast = None


def _ensure_ast() -> None:
    global ast
    if ast is None:
        ast = _get_ast()


def _canonical_chain(
    node: Any,
    module_aliases: dict[str, str],
    member_aliases: dict[str, str],
) -> str | None:
    _ensure_ast()
    parts: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name):
        return None
    parts.append(current.id)
    parts.reverse()
    root = parts[0]
    prefix = member_aliases.get(root)
    if prefix is None:
        prefix = module_aliases.get(root)
    if prefix is not None:
        return ".".join([prefix, *parts[1:]])
    return ".".join(parts)


def _contains_yield(node: Any) -> bool:
    _ensure_ast()
    stack = list(ast.iter_child_nodes(node))
    while stack:
        current = stack.pop()
        if isinstance(
            current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
        ):
            continue
        if isinstance(current, (ast.Yield, ast.YieldFrom)):
            return True
        stack.extend(ast.iter_child_nodes(current))
    return False


def _simple_comprehension_target(node: Any) -> bool:
    _ensure_ast()
    if isinstance(node, ast.Name):
        return True
    if isinstance(node, (ast.Tuple, ast.List)):
        return all(_simple_comprehension_target(elt) for elt in node.elts)
    if isinstance(node, ast.Starred):
        return _simple_comprehension_target(node.value)
    return False


class CompatibilityAnalyzer:
    def __init__(self, db: dict[str, Any], has_mount: bool) -> None:
        _ensure_ast()
        self.db = db
        self.has_mount = has_mount
        self.reasons: list[dict[str, Any]] = []
        self._seen: set[tuple[Any, ...]] = set()
        self.module_aliases: dict[str, str] = {}
        self.member_aliases: dict[str, str] = {}
        self.fs_nodes: list[Any] = []

    def add(self, code: str, detail: str, node: Any = None) -> None:
        line = getattr(node, "lineno", None) if node is not None else None
        col = getattr(node, "col_offset", None) if node is not None else None
        column = col + 1 if col is not None else None
        key = (code, detail, line, column)
        if key in self._seen:
            return
        self._seen.add(key)
        self.reasons.append(
            {"code": code, "detail": detail, "line": line, "column": column}
        )

    def mark_fs(self, node: Any) -> None:
        self.fs_nodes.append(node)

    def lookup_member(self, canonical: str, table: dict[str, str]) -> tuple[str, str] | None:
        if canonical in table:
            return canonical, table[canonical]
        for path, detail in table.items():
            if canonical.startswith(path + "."):
                return path, detail
        return None

    def _supported_module_prefix(self, canonical: str) -> str | None:
        for module in self.db["_supported_by_length"]:
            if canonical == module or canonical.startswith(module + "."):
                return module
        return None

    def check_member(self, canonical: str, node: Any) -> None:
        unsupported = self.lookup_member(canonical, self.db["unsupported_members"])
        if unsupported is not None:
            path, detail = unsupported
            self.add("unsupported_member", f"`{path}`: {detail}", node)
            return
        divergent = self.lookup_member(canonical, self.db["divergent_members"])
        if divergent is not None:
            path, detail = divergent
            self.add("monty_semantic_divergence", f"`{path}`: {detail}", node)
            return
        # Unknown members of supported modules must be treated as unsupported
        # instead of assuming every member of a known module works on Monty.
        module = self._supported_module_prefix(canonical)
        if module is None or canonical == module:
            return
        remainder = canonical[len(module) + 1 :]
        root_member = remainder.split(".", 1)[0]
        allowed = self.db["_allowed_members"].get(module)
        if allowed is not None and root_member in allowed:
            return
        path = f"{module}.{root_member}"
        self.add(
            "unsupported_member",
            f"`{path}` is not in the verified Monty member allowlist",
            node,
        )

    def validate_import(self, node: Any) -> None:
        _ensure_ast()
        supported = self.db["_supported_set"]
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                if name == "__future__" or name.startswith("__future__."):
                    self.add(
                        "unsupported_import",
                        "`import __future__` is not available in Monty; use `from __future__ import ...`",
                        node,
                    )
                elif name not in supported:
                    if name in self.db["_known_unsupported_set"]:
                        detail = f"module `{name}` is not supported by Monty"
                    else:
                        detail = (
                            f"module `{name}` is not in the verified Monty compatibility list"
                        )
                    self.add("unsupported_import", detail, node)
                root = name.split(".", 1)[0]
                if root in self.db["_fs_modules"] or name in self.db["_fs_modules"]:
                    self.mark_fs(node)
                binding = alias.asname or root
                if alias.asname:
                    self.module_aliases[binding] = name
                else:
                    self.module_aliases[binding] = root
            return

        module = node.module or ""
        if node.level > 0 or module == "":
            self.add(
                "relative_import_unsupported",
                "relative imports need a mounted package context and are not verified for SmartPy's Monty path",
                node,
            )
            return
        if module == "__future__":
            allowed_future = {
                "nested_scopes",
                "generators",
                "division",
                "absolute_import",
                "with_statement",
                "print_function",
                "unicode_literals",
                "generator_stop",
                "annotations",
            }
            for alias in node.names:
                if alias.name == "barry_as_FLUFL":
                    self.add(
                        "unsupported_future_feature",
                        "Monty rejects `from __future__ import barry_as_FLUFL`",
                        node,
                    )
                elif alias.name not in allowed_future:
                    self.add(
                        "unsupported_future_feature",
                        f"future feature `{alias.name}` is not in the verified list",
                        node,
                    )
                if alias.asname:
                    self.add(
                        "future_import_aliasing_unsupported",
                        "Monty rejects aliasing a __future__ feature",
                        node,
                    )
            return

        if module not in supported:
            if module in self.db["_known_unsupported_set"]:
                detail = f"module `{module}` is not supported by Monty"
            else:
                detail = f"module `{module}` is not in the verified Monty compatibility list"
            self.add("unsupported_import", detail, node)
        if module in self.db["_fs_modules"] or module.split(".", 1)[0] in self.db["_fs_modules"]:
            self.mark_fs(node)
        for alias in node.names:
            name = alias.name
            if name == "*":
                self.add(
                    "star_import_unresolved",
                    f"`from {module} import *` leaves imported names unresolved; routed conservatively",
                    node,
                )
                continue
            canonical = f"{module}.{name}"
            if canonical in self.db["_fs_calls"]:
                self.mark_fs(node)
            self.check_member(canonical, node)
            self.member_aliases[alias.asname or name] = canonical

    def run(self, tree: Any) -> list[dict[str, Any]]:
        _ensure_ast()
        allowed = self.db["_allowed_set"]
        rejected = self.db["_rejected_map"]
        # One walk reused by all analysis passes.
        nodes = list(ast.walk(tree))

        # 1. AST node whitelist. Any unknown node is conservatively unsupported.
        for node in nodes:
            node_name = type(node).__name__
            if node_name in rejected:
                self.add(
                    rejected[node_name],
                    f"`{node_name}` syntax is not supported by Monty's parser",
                    node,
                )
            elif node_name not in allowed:
                self.add(
                    "unknown_ast_node",
                    f"AST node `{node_name}` is not in the verified compatibility database",
                    node,
                )

        # 2. Imports and alias tables (needed to resolve later calls/attributes).
        for node in nodes:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                self.validate_import(node)

        user_classes = {
            node.name for node in nodes if isinstance(node, ast.ClassDef)
        }

        # 3. Structural checks, builtins, calls and member accesses.
        for node in nodes:
            if isinstance(node, ast.AsyncFunctionDef) and _contains_yield(node):
                self.add(
                    "async_generator_unsupported",
                    "Monty does not support async generator functions",
                    node,
                )
            elif isinstance(node, ast.comprehension):
                if node.is_async:
                    self.add(
                        "async_comprehension_unsupported",
                        "Monty does not support async comprehensions",
                        node,
                    )
                if not _simple_comprehension_target(node.target):
                    self.add(
                        "comprehension_target_unsupported",
                        "Monty requires comprehension targets to be names (or tuple/list unpacking of names), not attributes/subscripts",
                        node,
                    )
            elif isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
                if isinstance(node.elt, ast.Starred):
                    self.add(
                        "comprehension_unpacking_unsupported",
                        "Monty does not support unpacking in a comprehension result expression",
                        node.elt,
                    )
            elif isinstance(node, ast.DictComp):
                if isinstance(node.key, ast.Starred) or isinstance(node.value, ast.Starred):
                    self.add(
                        "comprehension_unpacking_unsupported",
                        "Monty does not support unpacking in a comprehension result expression",
                        node,
                    )
            elif isinstance(node, ast.ClassDef):
                for base in node.bases:
                    if not (
                        isinstance(base, ast.Name)
                        and (base.id in user_classes or base.id in ("object", "type"))
                    ):
                        self.add(
                            "class_base_unsupported",
                            "Monty classes may only inherit from classes defined in Python, `object`, or `type` (verified base names only)",
                            base,
                        )
                for keyword in node.keywords:
                    if keyword.arg is None:
                        self.add(
                            "class_kwargs_unpacking_unsupported",
                            "Monty rejects `**kwargs` in a class statement",
                            keyword,
                        )
                    elif keyword.arg != "metaclass":
                        self.add(
                            "class_keyword_unsupported",
                            f"class keyword `{keyword.arg}=...` is not in the verified capability set",
                            keyword,
                        )
            elif isinstance(node, ast.Name):
                if isinstance(node.ctx, ast.Load):
                    if node.id in self.db["_unsupported_builtins_set"]:
                        self.add(
                            "unsupported_builtin",
                            f"builtin `{node.id}` is not implemented by Monty",
                            node,
                        )
                    if node.id == "open" and node.id not in self.member_aliases:
                        self.mark_fs(node)
            elif isinstance(node, ast.Attribute):
                canonical = _canonical_chain(node, self.module_aliases, self.member_aliases)
                if canonical:
                    if canonical in self.db["_fs_calls"] or canonical == "builtins.open":
                        self.mark_fs(node)
                    self.check_member(canonical, node)
            elif isinstance(node, ast.Call):
                canonical: str | None
                if isinstance(node.func, ast.Name):
                    canonical = self.member_aliases.get(node.func.id)
                    if canonical is None:
                        canonical = self.module_aliases.get(node.func.id, node.func.id)
                elif isinstance(node.func, ast.Attribute):
                    canonical = _canonical_chain(
                        node.func, self.module_aliases, self.member_aliases
                    )
                else:
                    canonical = None
                if canonical is None:
                    continue

                if canonical in self.db["_unsupported_builtins_set"]:
                    self.add(
                        "unsupported_builtin",
                        f"builtin `{canonical}` is not implemented by Monty",
                        node,
                    )
                if canonical in self.db["_dynamic_code_set"] or canonical in (
                    "builtins.eval",
                    "builtins.exec",
                ):
                    self.add(
                        "dynamic_code_execution",
                        f"`{canonical}()` executes runtime-generated code that cannot be verified statically; routed conservatively",
                        node,
                    )
                if canonical in self.db["_fs_calls"] or canonical == "builtins.open":
                    self.mark_fs(node)
                self.check_member(canonical, node)

                if canonical == "dataclasses.dataclass":
                    for keyword in node.keywords:
                        if keyword.arg is None:
                            self.add(
                                "dataclass_option_unsupported",
                                "Monty dataclass() does not support **kwargs unpacking",
                                keyword,
                            )
                        elif keyword.arg not in self.db["_dataclass_kwargs"]:
                            self.add(
                                "dataclass_option_unsupported",
                                f"Monty dataclass() does not support option `{keyword.arg}` (only eq and frozen are verified)",
                                keyword,
                            )
                elif canonical == "dataclasses.field":
                    for keyword in node.keywords:
                        if keyword.arg is None or keyword.arg not in (
                            "default",
                            "default_factory",
                        ):
                            shown = "**kwargs" if keyword.arg is None else keyword.arg
                            self.add(
                                "dataclass_field_option_unsupported",
                                f"Monty field() does not support argument `{shown}` (only default and default_factory are verified)",
                                keyword,
                            )
                elif canonical == "asyncio.gather" and node.keywords:
                    self.add(
                        "asyncio_gather_kwargs_unsupported",
                        "Monty asyncio.gather() accepts positional awaitables only; keyword arguments are unsupported",
                        node,
                    )

        if self.fs_nodes and not self.has_mount:
            self.add(
                "filesystem_requires_mount",
                "filesystem access requires an explicit Monty mount (-m HOST::/virtual[::ro|rw|overlay]); no mount was provided",
                self.fs_nodes[0],
            )

        self.reasons.sort(
            key=lambda item: (
                item["line"] is None,
                item["line"] or 0,
                item["column"] or 0,
                item["code"],
                item["detail"],
            )
        )
        return self.reasons


def analyze_source(
    source_bytes: bytes,
    filename: str,
    db: dict[str, Any],
    has_mount: bool,
) -> dict[str, Any]:
    _ensure_ast()
    parse_error: dict[str, Any] | None = None
    try:
        tree = ast.parse(source_bytes, filename=filename)
    except SyntaxError as exc:
        parse_error = {
            "message": exc.msg or str(exc),
            "line": exc.lineno,
            "column": exc.offset,
        }
        reasons = [
            {
                "code": "syntax_error",
                "detail": f"syntax error: {parse_error['message']}",
                "line": exc.lineno,
                "column": exc.offset,
            }
        ]
        requires_mount = False
    except (ValueError, TypeError) as exc:
        parse_error = {"message": str(exc), "line": None, "column": None}
        reasons = [
            {
                "code": "syntax_error",
                "detail": f"syntax error: {parse_error['message']}",
                "line": None,
                "column": None,
            }
        ]
        requires_mount = False
    else:
        analyzer = CompatibilityAnalyzer(db, has_mount)
        reasons = analyzer.run(tree)
        requires_mount = bool(analyzer.fs_nodes)

    compatible = parse_error is None and not reasons
    return {
        "schema_version": 1,
        "analyzer_version": ANALYZER_VERSION,
        "compatibility_db_sha256": db["_sha256"],
        "monty_version": db.get("monty", {}).get("version"),
        "monty_source_commit": db.get("monty", {}).get("source_commit"),
        "cache_hit": False,
        "parse_error": parse_error,
        "compatible": compatible,
        "recommended_runtime": "monty" if compatible else "cpython",
        "requires_mount": requires_mount,
        "reasons": reasons,
    }
