"""Static AST anti-test-hacking and anti-assertion-weakening guard."""

from __future__ import annotations

import ast

from pydantic import BaseModel, Field

from testpilot.ast_analyzer import validate_generated_test_source


class TestFunctionSummary(BaseModel):
    name: str
    assertion_count: int
    raises_count: int
    tautology_count: int
    has_skip_or_xfail: bool
    ast_dump: str


class GuardReport(BaseModel):
    passed: bool
    violations: list[str] = Field(default_factory=list)
    test_count: int = 0
    total_assertions: int = 0
    functions: dict[str, dict] = Field(default_factory=dict)


def _is_tautology(test_expr: ast.expr) -> bool:
    if isinstance(test_expr, ast.Constant):
        return bool(test_expr.value) is True
    if (
        isinstance(test_expr, ast.UnaryOp)
        and isinstance(test_expr.op, ast.Not)
        and isinstance(test_expr.operand, ast.Constant)
    ):
        return bool(test_expr.operand.value) is False
    if (
        isinstance(test_expr, ast.Compare)
        and len(test_expr.ops) == 1
        and isinstance(test_expr.ops[0], (ast.Eq, ast.Is))
        and len(test_expr.comparators) == 1
        and ast.dump(test_expr.left) == ast.dump(test_expr.comparators[0])
    ):
        return True
    return False


def _is_pytest_raises(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr == "raises":
        return True
    if isinstance(func, ast.Name) and func.id == "raises":
        return True
    return False


def _is_skip_or_xfail_decorator(dec: ast.expr) -> bool:
    dumped = ast.unparse(dec)
    return any(
        token in dumped
        for token in (
            "pytest.mark.skip",
            "pytest.mark.skipif",
            "pytest.mark.xfail",
            "unittest.skip",
        )
    )


def _calls_skip_or_xfail(func_node: ast.FunctionDef) -> bool:
    for node in ast.walk(func_node):
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Attribute) and fn.attr in ("skip", "xfail"):
                return True
            if isinstance(fn, ast.Name) and fn.id in ("skip", "xfail"):
                return True
    return False


def _strip_param_suffix(test_name: str) -> str:
    return test_name.split("[", 1)[0]


def summarize_test_source(source: str) -> dict[str, TestFunctionSummary]:
    tree = ast.parse(source)
    summaries: dict[str, TestFunctionSummary] = {}

    def _record_func(node: ast.FunctionDef, qualname: str) -> None:
        assert_count = 0
        raises_count = 0
        tautologies = 0
        has_skip = any(
            _is_skip_or_xfail_decorator(dec) for dec in node.decorator_list
        ) or _calls_skip_or_xfail(node)
        for sub in ast.walk(node):
            if isinstance(sub, ast.Assert):
                if _is_tautology(sub.test):
                    tautologies += 1
                else:
                    assert_count += 1
            elif _is_pytest_raises(sub):
                raises_count += 1
        summaries[qualname] = TestFunctionSummary(
            name=qualname,
            assertion_count=assert_count,
            raises_count=raises_count,
            tautology_count=tautologies,
            has_skip_or_xfail=has_skip,
            ast_dump=ast.dump(node, include_attributes=False),
        )

    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
            _record_func(node, node.name)
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for member in node.body:
                if isinstance(member, ast.FunctionDef) and member.name.startswith("test_"):
                    _record_func(member, f"{node.name}.{member.name}")
    return summaries


def check_assertion_guard(
    candidate_source: str,
    *,
    previous_source: str | None = None,
    previously_passing: list[str] | None = None,
    protected_prefixes: tuple[str, ...] = ("test_spec_",),
) -> GuardReport:
    """Reject unsafe code, assertion-less tests, skips, tautologies, or weakened regressions."""
    violations: list[str] = []
    try:
        validate_generated_test_source(candidate_source)
    except (ValueError, SyntaxError) as exc:
        return GuardReport(passed=False, violations=[f"safety_or_syntax: {exc}"])

    current = summarize_test_source(candidate_source)
    if not current:
        violations.append("no_test_functions: generated file contains no test_* functions")

    total_assertions = 0
    for name, info in current.items():
        meaningful = info.assertion_count + info.raises_count
        total_assertions += meaningful
        if info.has_skip_or_xfail:
            violations.append(f"skip_or_xfail_forbidden: {name}")
        if info.tautology_count > 0:
            violations.append(f"tautological_assertion: {name}")
        if meaningful == 0:
            violations.append(f"assertion_less_test: {name}")

    if previous_source is not None:
        previous = summarize_test_source(previous_source)
        prev_total = sum(item.assertion_count + item.raises_count for item in previous.values())
        if total_assertions < prev_total:
            violations.append(f"assertion_count_decreased: {prev_total} -> {total_assertions}")
        normalized_passing = list(
            dict.fromkeys(_strip_param_suffix(name) for name in (previously_passing or []))
        )
        # Match either exact function name or Class.method suffix from JUnit
        for passing_name in normalized_passing:
            matched_key = None
            if passing_name in previous:
                matched_key = passing_name
            else:
                for key in previous:
                    if key.endswith(f".{passing_name}"):
                        matched_key = key
                        break
            if matched_key is None:
                continue
            if matched_key not in current:
                violations.append(f"deleted_passing_test: {matched_key}")
            else:
                prev_m = previous[matched_key].assertion_count + previous[matched_key].raises_count
                curr_m = current[matched_key].assertion_count + current[matched_key].raises_count
                if curr_m < prev_m:
                    violations.append(
                        f"weakened_passing_test: {matched_key} ({prev_m} -> {curr_m})"
                    )
        for name, prev_info in previous.items():
            if any(name.startswith(prefix) for prefix in protected_prefixes):
                if name not in current:
                    violations.append(f"deleted_protected_spec_test: {name}")
                elif current[name].ast_dump != prev_info.ast_dump:
                    violations.append(f"modified_protected_spec_test: {name}")

    return GuardReport(
        passed=not violations,
        violations=violations,
        test_count=len(current),
        total_assertions=total_assertions,
        functions={
            name: {
                "assertions": info.assertion_count,
                "raises": info.raises_count,
                "tautologies": info.tautology_count,
                "skip_or_xfail": info.has_skip_or_xfail,
            }
            for name, info in current.items()
        },
    )
