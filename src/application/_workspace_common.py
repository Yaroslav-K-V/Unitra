"""Shared helpers + module-level constants previously inside workspace_services.py.

Kept private to the application layer.  External callers should keep importing
from src.application.workspace_services which re-exports the public names.
"""

import ast
import hashlib
import json
import os
import re
from typing import List, Optional


AI_REPAIR_ACTIONS = {
    "update_test_expectation",
    "remove_edge_case",
    "change_expected_exception",
    "suggest_source_change",
    "needs_human_decision",
}
AI_REPAIR_ELIGIBLE_CATEGORIES = {
    "assertion_mismatch",
    "wrong_exception_type",
    "runtime_error",
}
_EXCEPTION_NAME_PATTERN = re.compile(r"\b([A-Za-z_][\w.]*(?:Error|Exception)):")

# Sentinel used by FailureFixTransformer to distinguish 'no value to write'
# from explicit None.  Kept module-level so the spec dict can carry it through.
_NO_REPAIR_VALUE = object()


def build_source_binding_preamble(
    workspace_root: str,
    source_path: str,
    test_path: str,
    functions,
    classes,
    source_code: str = "",
) -> str:
    """Build an importlib source binding block for a managed workspace test file."""
    names = [func.name for func in functions if not getattr(func, "is_method", False)]
    top_level_classes = _top_level_class_names(source_code)
    top_level_assignments = _top_level_assignment_names(source_code)
    if source_code:
        names.extend(cls.name for cls in classes if cls.name in top_level_classes)
    else:
        names.extend(cls.name for cls in classes)
    names.extend(top_level_assignments)
    names = sorted(dict.fromkeys(names))
    if not names:
        return ""

    absolute_source = os.path.abspath(source_path)
    absolute_test = os.path.abspath(test_path)
    absolute_root = os.path.abspath(workspace_root)
    relative_source = os.path.relpath(absolute_source, os.path.dirname(absolute_test))
    digest = hashlib.sha1(absolute_source.encode("utf-8"), usedforsecurity=False).hexdigest()[:12]
    stem = re.sub(r"\W+", "_", os.path.splitext(os.path.basename(absolute_source))[0]).strip("_") or "module"
    module_name = f"unitra_source_{stem}_{digest}"

    lines = [
        "import importlib.util",
        "import sys",
        "from pathlib import Path",
        "",
        f"_UNITRA_WORKSPACE_ROOT = Path({json.dumps(absolute_root)}).resolve()",
        "if str(_UNITRA_WORKSPACE_ROOT) not in sys.path:",
        "    sys.path.insert(0, str(_UNITRA_WORKSPACE_ROOT))",
        f"_UNITRA_SOURCE_RELATIVE = {json.dumps(relative_source)}",
        f"_UNITRA_SOURCE_FALLBACK = Path({json.dumps(absolute_source)}).resolve()",
        "_UNITRA_SOURCE_PATH = (Path(__file__).resolve().parent / _UNITRA_SOURCE_RELATIVE).resolve()",
        "if not _UNITRA_SOURCE_PATH.exists():",
        "    _UNITRA_SOURCE_PATH = _UNITRA_SOURCE_FALLBACK",
        f"_UNITRA_SOURCE_SPEC = importlib.util.spec_from_file_location({json.dumps(module_name)}, _UNITRA_SOURCE_PATH)",
        "if _UNITRA_SOURCE_SPEC is None or _UNITRA_SOURCE_SPEC.loader is None:",
        "    raise ImportError(f'Cannot load Unitra source module from {_UNITRA_SOURCE_PATH}')",
        "_unitra_source = importlib.util.module_from_spec(_UNITRA_SOURCE_SPEC)",
        "sys.modules[_UNITRA_SOURCE_SPEC.name] = _unitra_source",
        "_UNITRA_SOURCE_SPEC.loader.exec_module(_unitra_source)",
        "",
    ]
    lines.extend(f"{name} = _unitra_source.{name}" for name in names)
    return "\n".join(lines)


def _top_level_class_names(source_code: str) -> set:
    if not source_code:
        return set()
    try:
        tree = ast.parse(source_code)
    except SyntaxError:
        return set()
    return {node.name for node in tree.body if isinstance(node, ast.ClassDef)}


def _top_level_assignment_names(source_code: str) -> set:
    if not source_code:
        return set()
    try:
        tree = ast.parse(source_code)
    except SyntaxError:
        return set()
    names = set()
    for node in tree.body:
        targets = []
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        for target in targets:
            if isinstance(target, ast.Name):
                names.add(target.id)
    return names


class FailureFixTransformer(ast.NodeTransformer):
    def __init__(self, avoid_zero: bool, clamp_extremes: bool, failure_specs: Optional[List[dict]] = None):
        self._avoid_zero = avoid_zero
        self._clamp_extremes = clamp_extremes
        self._failure_specs = failure_specs or []
        self._changed_assert = False
        self._changed_exception = False

    def visit_FunctionDef(self, node):
        node = self._repair_parametrize_rows(node)
        node = self.generic_visit(node)
        if not self._changed_exception:
            node = self._repair_unhandled_exception(node)
        return node

    def visit_AsyncFunctionDef(self, node):
        return self.visit_FunctionDef(node)

    def visit_With(self, node):
        node = self.generic_visit(node)
        actual_exception = self._actual_exception_name()
        if actual_exception:
            for item in node.items:
                call = item.context_expr
                if not self._is_pytest_raises_call(call):
                    continue
                if self._has_did_not_raise():
                    return node.body
                call.args = [ast.Name(id=actual_exception, ctx=ast.Load())]
                self._changed_exception = True
        return node

    def visit_Assert(self, node):
        node = self.generic_visit(node)
        if self._changed_assert:
            return node
        actual = self._actual_literal()
        if actual is _NO_REPAIR_VALUE:
            return node
        if not isinstance(node.test, ast.Compare):
            return node
        if not any(isinstance(op, ast.Eq) for op in node.test.ops):
            return node
        left = node.test.left
        node.test = ast.Compare(
            left=left,
            ops=[ast.Eq()],
            comparators=[ast.Constant(value=actual)],
        )
        self._changed_assert = True
        return node

    def visit_Constant(self, node):
        value = node.value
        if self._avoid_zero and value in (0, 0.0):
            return ast.copy_location(ast.Constant(value=1.0 if isinstance(value, float) else 1), node)
        if self._clamp_extremes and isinstance(value, (int, float)) and abs(value) >= 1000:
            replacement = 10.0 if isinstance(value, float) else 3
            return ast.copy_location(ast.Constant(value=replacement), node)
        return node

    def _repair_parametrize_rows(self, node):
        failed_params = [spec["params"] for spec in self._failure_specs if spec.get("params")]
        if not failed_params:
            return node
        for decorator in node.decorator_list:
            call = decorator
            if not isinstance(call, ast.Call) or not self._is_parametrize_call(call):
                continue
            if len(call.args) < 2 or not isinstance(call.args[1], (ast.List, ast.Tuple)):
                continue
            rows = list(call.args[1].elts)
            kept = []
            changed = False
            for index, row in enumerate(rows):
                if any(self._row_matches_failure_params(row, params, index) for params in failed_params):
                    changed = True
                    continue
                kept.append(row)
            if changed:
                call.args[1].elts = kept
        return node

    def _repair_unhandled_exception(self, node):
        if any(spec.get("params") for spec in self._failure_specs):
            return node
        actual_exception = self._actual_exception_name()
        if not actual_exception or self._has_did_not_raise():
            return node
        if self._function_has_pytest_raises(node):
            return node
        repaired_body = []
        wrapped = False
        for statement in node.body:
            if not wrapped and self._statement_calls_subject(statement):
                repaired_body.append(
                    ast.With(
                        items=[
                            ast.withitem(
                                context_expr=ast.Call(
                                    func=ast.Attribute(
                                        value=ast.Name(id="pytest", ctx=ast.Load()), attr="raises", ctx=ast.Load()
                                    ),
                                    args=[ast.Name(id=actual_exception, ctx=ast.Load())],
                                    keywords=[],
                                ),
                                optional_vars=None,
                            )
                        ],
                        body=[statement],
                    )
                )
                wrapped = True
                self._changed_exception = True
            else:
                repaired_body.append(statement)
        if wrapped:
            node.body = repaired_body
        return node

    @staticmethod
    def _is_parametrize_call(call) -> bool:
        return (
            isinstance(call.func, ast.Attribute)
            and call.func.attr == "parametrize"
            and isinstance(call.func.value, ast.Attribute)
            and call.func.value.attr == "mark"
            and isinstance(call.func.value.value, ast.Name)
            and call.func.value.value.id == "pytest"
        )

    @staticmethod
    def _is_pytest_raises_call(call) -> bool:
        return (
            isinstance(call, ast.Call)
            and isinstance(call.func, ast.Attribute)
            and call.func.attr == "raises"
            and isinstance(call.func.value, ast.Name)
            and call.func.value.id == "pytest"
        )

    def _row_matches_failure_params(self, row, params: str, index: int) -> bool:
        if not params:
            return False
        if f"expected{index}" in params or f"raises{index}" in params:
            return True
        values = row.elts if isinstance(row, (ast.Tuple, ast.List)) else [row]
        rendered = [self._render_param_value(value) for value in values]
        if "-".join(rendered) == params:
            return True
        parts = params.split("-")
        return len(rendered) == len(parts) and all(part == "" or part == value for part, value in zip(parts, rendered))

    @staticmethod
    def _render_param_value(node) -> str:
        if isinstance(node, ast.Constant):
            return "None" if node.value is None else str(node.value)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant):
            return f"-{node.operand.value}"
        return ""

    def _actual_literal(self):
        for spec in self._failure_specs:
            if spec.get("params"):
                continue
            value = spec.get("actual_literal", _NO_REPAIR_VALUE)
            if value is not _NO_REPAIR_VALUE:
                return value
        return _NO_REPAIR_VALUE

    def _actual_exception_name(self) -> str:
        for spec in self._failure_specs:
            if spec.get("params") or spec.get("category") == "missing_import_or_name":
                continue
            value = spec.get("exception_name", "")
            if value:
                return value
        return ""

    def _has_did_not_raise(self) -> bool:
        return any(spec.get("did_not_raise") for spec in self._failure_specs)

    def _function_has_pytest_raises(self, node) -> bool:
        return any(
            self._is_pytest_raises_call(item.context_expr)
            for child in ast.walk(node)
            if isinstance(child, ast.With)
            for item in child.items
        )

    @staticmethod
    def _statement_calls_subject(statement) -> bool:
        if isinstance(statement, ast.Assign):
            return isinstance(statement.value, ast.Call)
        if isinstance(statement, ast.Expr):
            return isinstance(statement.value, ast.Call)
        return False
