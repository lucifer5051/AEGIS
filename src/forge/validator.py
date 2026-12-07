"""Deterministic, fail-closed AST validator for pure-function forged skills."""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from typing import List

VALIDATOR_VERSION = "1.0"
MAX_CODE_CHARS = 6000
MAX_AST_NODES = 600

ALLOWED_IMPORTS = frozenset({
    "json",
    "re",
    "math",
    "datetime",
    "string",
    "textwrap",
    "itertools",
    "collections",
    "statistics",
    "csv",
    "io",
    "decimal",
    "fractions",
    "unicodedata",
    "base64",
    "hashlib",
    "html",
    "difflib",
    "functools",
    "operator",
})

FORBIDDEN_CALLS = frozenset({
    "__import__",
    "eval",
    "exec",
    "compile",
    "open",
    "input",
    "breakpoint",
    "globals",
    "locals",
    "vars",
    "setattr",
    "delattr",
})


@dataclass(frozen=True)
class ForgeViolation:
    code: str
    line: int
    message: str


@dataclass(frozen=True)
class ValidationResult:
    valid: bool
    pure: bool
    violations: List[ForgeViolation] = field(default_factory=list)
    ast_nodes: int = 0


def _is_constant_expr(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return all(_is_constant_expr(elt) for elt in node.elts)
    if isinstance(node, ast.Dict):
        return all(
            (k is not None and _is_constant_expr(k) and _is_constant_expr(v))
            for k, v in zip(node.keys, node.values)
        )
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        return _is_constant_expr(node.operand)
    return False


def validate_skill_code(
    code: str,
    *,
    max_chars: int = MAX_CODE_CHARS,
    max_ast_nodes: int = MAX_AST_NODES,
) -> ValidationResult:
    """Validate forged skill Python source statically. Fail closed on any violation."""
    violations: List[ForgeViolation] = []
    if len(code) > max_chars:
        violations.append(ForgeViolation("FORGE_LENGTH", 1, f"Code exceeds {max_chars} chars ({len(code)})."))

    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        violations.append(ForgeViolation("FORGE_SYNTAX", exc.lineno or 1, f"SyntaxError: {exc.msg}"))
        return ValidationResult(valid=False, pure=False, violations=violations, ast_nodes=0)

    node_count = sum(1 for _ in ast.walk(tree))
    if node_count > max_ast_nodes:
        violations.append(ForgeViolation("FORGE_AST_LIMIT", 1, f"AST node count {node_count} exceeds {max_ast_nodes}."))

    # Top-level statement rules & entry-point check
    run_funcs: List[ast.FunctionDef] = []
    for stmt in tree.body:
        line = getattr(stmt, "lineno", 1)
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(stmt, ast.FunctionDef):
            if stmt.name == "run":
                run_funcs.append(stmt)
            continue
        if isinstance(stmt, ast.ClassDef):
            continue
        if isinstance(stmt, ast.Assign):
            if not all(isinstance(t, ast.Name) for t in stmt.targets) or not _is_constant_expr(stmt.value):
                violations.append(ForgeViolation("FORGE_TOPLEVEL", line, "Top-level assignments must be simple constants."))
            continue
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and (
            stmt.value is None or _is_constant_expr(stmt.value)
        ):
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
            continue
        violations.append(
            ForgeViolation("FORGE_TOPLEVEL", line, f"Forbidden top-level statement: {type(stmt).__name__}.")
        )

    if len(run_funcs) != 1:
        violations.append(
            ForgeViolation("FORGE_ENTRY", 1, f"Expected exactly 1 top-level 'run(args)' function, found {len(run_funcs)}.")
        )
    else:
        fn = run_funcs[0]
        pos_count = len(fn.args.posonlyargs) + len(fn.args.args)
        if pos_count != 1 or fn.args.vararg is not None or fn.args.kwarg is not None:
            violations.append(
                ForgeViolation("FORGE_ENTRY", fn.lineno, "Function 'run' must accept exactly one positional argument (args).")
            )

    # Full AST walk for imports, calls, dunders, global/nonlocal
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 1)
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in ALLOWED_IMPORTS:
                    violations.append(ForgeViolation("FORGE_IMPORT", line, f"Import '{alias.name}' is not allowed."))
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if node.level > 0 or root not in ALLOWED_IMPORTS:
                violations.append(
                    ForgeViolation("FORGE_IMPORT", line, f"Import from '{node.module}' is not allowed.")
                )
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            violations.append(ForgeViolation("FORGE_GLOBAL", line, "Use of 'global'/'nonlocal' is forbidden."))
        elif isinstance(node, ast.Name):
            if node.id.startswith("__") and node.id != "__name__":
                violations.append(ForgeViolation("FORGE_DUNDER", line, f"Dunder name '{node.id}' is forbidden."))
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                violations.append(ForgeViolation("FORGE_DUNDER", line, f"Dunder attribute '{node.attr}' is forbidden."))
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                fname = node.func.id
                if fname in FORBIDDEN_CALLS:
                    violations.append(ForgeViolation("FORGE_CALL", line, f"Call to '{fname}' is forbidden."))
                elif fname == "getattr":
                    if (
                        len(node.args) < 2
                        or not isinstance(node.args[1], ast.Constant)
                        or not isinstance(node.args[1].value, str)
                        or node.args[1].value.startswith("__")
                    ):
                        violations.append(
                            ForgeViolation("FORGE_CALL", line, "getattr() requires a non-dunder string literal attribute.")
                        )

    is_valid = len(violations) == 0
    return ValidationResult(valid=is_valid, pure=is_valid, violations=violations, ast_nodes=node_count)
