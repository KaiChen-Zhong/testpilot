"""Tree-sitter based Python AST analyzer, doctest extractor, and safety guard."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

import tree_sitter_python
from pydantic import BaseModel, Field
from tree_sitter import Language, Node, Parser

_PY_LANGUAGE = Language(tree_sitter_python.language())
_FORBIDDEN_IMPORTS = frozenset(
    {
        "subprocess",
        "socket",
        "shutil",
        "ctypes",
        "urllib",
        "requests",
        "httpx",
        "webbrowser",
        "multiprocessing",
    }
)
_FORBIDDEN_CALLS = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "__import__",
        "system",
        "popen",
        "remove",
        "unlink",
        "rmdir",
        "rmtree",
        "chmod",
        "chown",
    }
)


class ParamSpec(BaseModel):
    name: str
    annotation: str | None = None
    default: str | None = None
    keyword_only: bool = False


class BranchNode(BaseModel):
    line: int
    end_line: int
    kind: str
    expression: str
    literals: list[Any] = Field(default_factory=list)
    raised_exception: str | None = None


class DoctestExample(BaseModel):
    source: str
    expected: str | None = None


class FunctionSpec(BaseModel):
    name: str
    line: int
    end_line: int
    params: list[ParamSpec] = Field(default_factory=list)
    return_annotation: str | None = None
    docstring: str = ""
    raises: list[str] = Field(default_factory=list)
    branches: list[BranchNode] = Field(default_factory=list)
    doctests: list[DoctestExample] = Field(default_factory=list)


class ClassSpec(BaseModel):
    name: str
    line: int
    bases: list[str] = Field(default_factory=list)
    fields: list[ParamSpec] = Field(default_factory=list)
    is_exception: bool = False
    is_dataclass: bool = False


class ModuleSpec(BaseModel):
    module_name: str
    file_path: str
    line_count: int
    classes: list[ClassSpec] = Field(default_factory=list)
    functions: list[FunctionSpec] = Field(default_factory=list)
    constants: dict[str, Any] = Field(default_factory=dict)
    constant_keys: dict[str, list[Any]] = Field(default_factory=dict)
    literal_aliases: dict[str, list[Any]] = Field(default_factory=dict)
    string_literals: list[str] = Field(default_factory=list)


def _node_text(source: bytes, node: Node | None) -> str:
    if node is None:
        return ""
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _extract_doctests(docstring: str) -> list[DoctestExample]:
    examples: list[DoctestExample] = []
    lines = docstring.splitlines()
    idx = 0
    while idx < len(lines):
        stripped = lines[idx].strip()
        if stripped.startswith(">>> "):
            code_lines = [stripped[4:]]
            idx += 1
            while idx < len(lines) and lines[idx].strip().startswith("... "):
                code_lines.append(lines[idx].strip()[4:])
                idx += 1
            expected_lines: list[str] = []
            while idx < len(lines):
                cand = lines[idx].strip()
                if not cand or cand.startswith(">>> ") or cand.startswith(".. "):
                    break
                expected_lines.append(cand)
                idx += 1
            examples.append(
                DoctestExample(
                    source="\n".join(code_lines),
                    expected="\n".join(expected_lines) if expected_lines else None,
                )
            )
            continue
        idx += 1
    return examples


def _extract_literals(expr_src: str) -> list[Any]:
    literals: list[Any] = []
    try:
        parsed = ast.parse(expr_src, mode="eval")
    except SyntaxError:
        return literals
    for node in ast.walk(parsed):
        if isinstance(node, ast.Constant) and isinstance(
            node.value, (int, float, str, bool, type(None))
        ):
            literals.append(node.value)
        elif (
            isinstance(node, ast.UnaryOp)
            and isinstance(node.op, ast.USub)
            and isinstance(node.operand, ast.Constant)
            and isinstance(node.operand.value, (int, float))
        ):
            literals.append(-node.operand.value)
    return literals


def _classify_condition(expr_src: str) -> str:
    if ".endswith(" in expr_src:
        return "endswith"
    if ".startswith(" in expr_src:
        return "startswith"
    if "isinstance(" in expr_src or "type(" in expr_src:
        return "type_check"
    if " in " in expr_src or " not in " in expr_src:
        return "membership"
    if any(op in expr_src for op in ("<=", ">=", "<", ">")):
        return "range_comparison"
    if "==" in expr_src or "!=" in expr_src:
        return "equality"
    return "predicate"


def _find_first_raise(source: bytes, block: Node | None) -> str | None:
    if block is None:
        return None
    stack = [block]
    while stack:
        node = stack.pop()
        if node.type == "raise_statement":
            text = _node_text(source, node)
            match = re.search(r"raise\s+([A-Za-z_][A-Za-z0-9_]*)", text)
            if match:
                return match.group(1)
        stack.extend(reversed(node.children))
    return None


def _collect_branches(source: bytes, body: Node | None) -> tuple[list[BranchNode], list[str]]:
    branches: list[BranchNode] = []
    raises: list[str] = []
    if body is None:
        return branches, raises

    def visit(node: Node) -> None:
        if node.type in ("if_statement", "elif_clause"):
            cond = node.child_by_field_name("condition")
            consequence = node.child_by_field_name("consequence")
            expr = _node_text(source, cond).strip()
            raised = _find_first_raise(source, consequence)
            branches.append(
                BranchNode(
                    line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    kind=_classify_condition(expr),
                    expression=expr,
                    literals=_extract_literals(expr),
                    raised_exception=raised,
                )
            )
        elif node.type == "except_clause":
            text = _node_text(source, node).splitlines()[0].strip()
            raised = _find_first_raise(source, node)
            branches.append(
                BranchNode(
                    line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    kind="except_handler",
                    expression=text,
                    literals=[],
                    raised_exception=raised,
                )
            )
        elif node.type == "while_statement":
            cond = node.child_by_field_name("condition")
            expr = _node_text(source, cond).strip()
            branches.append(
                BranchNode(
                    line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    kind="loop_condition",
                    expression=expr,
                    literals=_extract_literals(expr),
                )
            )
        elif node.type == "raise_statement":
            text = _node_text(source, node)
            match = re.search(r"raise\s+([A-Za-z_][A-Za-z0-9_]*)", text)
            if match and match.group(1) not in raises:
                raises.append(match.group(1))
        for child in node.children:
            visit(child)

    visit(body)
    return branches, raises


def _extract_docstring(source: bytes, body: Node | None) -> str:
    if body is None:
        return ""
    for child in body.named_children:
        if child.type == "expression_statement" and child.named_children:
            first = child.named_children[0]
            if first.type == "string":
                raw = _node_text(source, first)
                try:
                    val = ast.literal_eval(raw)
                    return val if isinstance(val, str) else ""
                except (SyntaxError, ValueError):
                    return ""
        break
    return ""


def _parse_params(source: bytes, params_node: Node | None) -> list[ParamSpec]:
    if params_node is None:
        return []
    result: list[ParamSpec] = []
    kw_only = False
    for child in params_node.children:
        text = _node_text(source, child).strip()
        if text == "*":
            kw_only = True
            continue
        if child.type == "identifier":
            result.append(ParamSpec(name=text, keyword_only=kw_only))
        elif child.type == "typed_parameter":
            name_node = child.children[0]
            ann_node = child.child_by_field_name("type")
            result.append(
                ParamSpec(
                    name=_node_text(source, name_node).strip(),
                    annotation=_node_text(source, ann_node).strip() if ann_node else None,
                    keyword_only=kw_only,
                )
            )
        elif child.type == "default_parameter":
            name_node = child.child_by_field_name("name")
            val_node = child.child_by_field_name("value")
            result.append(
                ParamSpec(
                    name=_node_text(source, name_node).strip(),
                    default=_node_text(source, val_node).strip() if val_node else None,
                    keyword_only=kw_only,
                )
            )
        elif child.type == "typed_default_parameter":
            name_node = child.child_by_field_name("name")
            ann_node = child.child_by_field_name("type")
            val_node = child.child_by_field_name("value")
            result.append(
                ParamSpec(
                    name=_node_text(source, name_node).strip(),
                    annotation=_node_text(source, ann_node).strip() if ann_node else None,
                    default=_node_text(source, val_node).strip() if val_node else None,
                    keyword_only=kw_only,
                )
            )
    return result


def analyze_python_file(path: Path, *, module_name: str | None = None) -> ModuleSpec:
    """Parse any Python source file with Tree-sitter into a structured ModuleSpec."""
    raw_bytes = path.read_bytes()
    source_text = raw_bytes.decode("utf-8")
    parser = Parser(_PY_LANGUAGE)
    tree = parser.parse(raw_bytes)
    if tree.root_node.has_error:
        raise ValueError(f"Target Python file has syntax errors: {path}")

    classes: list[ClassSpec] = []
    functions: list[FunctionSpec] = []
    constants: dict[str, Any] = {}
    constant_keys: dict[str, list[Any]] = {}
    literal_aliases: dict[str, list[Any]] = {}
    string_literals: list[str] = []

    def handle_def(node: Node, decorated_text: str = "") -> None:
        if node.type == "function_definition":
            name_node = node.child_by_field_name("name")
            name = _node_text(raw_bytes, name_node)
            if name.startswith("_"):
                return
            params = _parse_params(raw_bytes, node.child_by_field_name("parameters"))
            ret_node = node.child_by_field_name("return_type")
            body = node.child_by_field_name("body")
            doc = _extract_docstring(raw_bytes, body)
            branches, raises = _collect_branches(raw_bytes, body)
            functions.append(
                FunctionSpec(
                    name=name,
                    line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    params=params,
                    return_annotation=_node_text(raw_bytes, ret_node).strip() if ret_node else None,
                    docstring=doc,
                    raises=raises,
                    branches=branches,
                    doctests=_extract_doctests(doc),
                )
            )
        elif node.type == "class_definition":
            name_node = node.child_by_field_name("name")
            name = _node_text(raw_bytes, name_node)
            supers_node = node.child_by_field_name("superclasses")
            bases: list[str] = []
            if supers_node is not None:
                for arg in supers_node.named_children:
                    bases.append(_node_text(raw_bytes, arg).strip())
            is_exc = any("Error" in b or "Exception" in b for b in bases)
            is_dc = "@dataclass" in decorated_text
            fields: list[ParamSpec] = []
            body = node.child_by_field_name("body")
            if is_dc and body is not None:
                for stmt in body.named_children:
                    if stmt.type == "expression_statement" and stmt.named_children:
                        assign = stmt.named_children[0]
                        if assign.type == "assignment":
                            left = assign.child_by_field_name("left")
                            ann = assign.child_by_field_name("type")
                            right = assign.child_by_field_name("right")
                            if left is not None and ann is not None:
                                fields.append(
                                    ParamSpec(
                                        name=_node_text(raw_bytes, left).strip(),
                                        annotation=_node_text(raw_bytes, ann).strip(),
                                        default=_node_text(raw_bytes, right).strip()
                                        if right is not None
                                        else None,
                                    )
                                )
            classes.append(
                ClassSpec(
                    name=name,
                    line=node.start_point[0] + 1,
                    bases=bases,
                    fields=fields,
                    is_exception=is_exc,
                    is_dataclass=is_dc,
                )
            )

    for child in tree.root_node.named_children:
        if child.type in ("function_definition", "class_definition"):
            handle_def(child)
        elif child.type == "decorated_definition":
            dec_text = _node_text(raw_bytes, child)
            defn = child.child_by_field_name("definition")
            if defn is not None:
                handle_def(defn, decorated_text=dec_text)
        elif child.type == "expression_statement" and child.named_children:
            assign = child.named_children[0]
            if assign.type == "assignment":
                left = _node_text(raw_bytes, assign.child_by_field_name("left")).strip()
                right = _node_text(raw_bytes, assign.child_by_field_name("right")).strip()
                if right.startswith("Literal["):
                    try:
                        parsed_lit = ast.parse(right, mode="eval").body
                        if isinstance(parsed_lit, ast.Subscript):
                            sl = parsed_lit.slice
                            elts = sl.elts if isinstance(sl, ast.Tuple) else [sl]
                            vals = [
                                e.value
                                for e in elts
                                if isinstance(e, ast.Constant)
                                and isinstance(e.value, (str, int, bool))
                            ]
                            if vals:
                                literal_aliases[left] = vals
                    except SyntaxError:
                        pass
                if left.isupper() and right:
                    try:
                        val = ast.literal_eval(right)
                        if isinstance(val, dict):
                            constant_keys[left] = list(val.keys())
                            val = {
                                k: sorted(v) if isinstance(v, set) else v for k, v in val.items()
                            }
                        elif isinstance(val, set):
                            val = sorted(val)
                        constants[left] = val
                    except (SyntaxError, ValueError):
                        try:
                            parsed_expr = ast.parse(right, mode="eval").body
                            if isinstance(parsed_expr, ast.Dict):
                                keys = [
                                    k.value
                                    for k in parsed_expr.keys
                                    if isinstance(k, ast.Constant)
                                    and isinstance(k.value, (str, int))
                                ]
                                if keys:
                                    constant_keys[left] = keys
                        except SyntaxError:
                            pass

    # Collect short domain-relevant string literals appearing inside function bodies
    try:
        mod_ast = ast.parse(source_text)
        seen_str: set[str] = set()
        for node in ast.walk(mod_ast):
            if isinstance(node, ast.FunctionDef) and not node.name.startswith("_"):
                doc_node = (
                    node.body[0].value
                    if (
                        node.body
                        and isinstance(node.body[0], ast.Expr)
                        and isinstance(node.body[0].value, ast.Constant)
                    )
                    else None
                )
                for sub in ast.walk(node):
                    if (
                        isinstance(sub, ast.Constant)
                        and isinstance(sub.value, str)
                        and sub is not doc_node
                        and 1 <= len(sub.value) <= 24
                        and " " not in sub.value
                        and sub.value not in seen_str
                    ):
                        seen_str.add(sub.value)
                        string_literals.append(sub.value)
    except SyntaxError:
        pass

    return ModuleSpec(
        module_name=module_name or path.stem,
        file_path=str(path.resolve()),
        line_count=len(source_text.splitlines()),
        classes=classes,
        functions=functions,
        constants=constants,
        constant_keys=constant_keys,
        literal_aliases=literal_aliases,
        string_literals=string_literals[:60],
    )


def validate_generated_test_source(source: str) -> None:
    """Validate generated pytest code with Tree-sitter syntax check and AST safety guard."""
    parser = Parser(_PY_LANGUAGE)
    tree = parser.parse(source.encode("utf-8"))
    if tree.root_node.has_error:
        raise ValueError("Generated script failed Tree-sitter syntax validation")

    parsed = ast.parse(source)
    for node in ast.walk(parsed):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_pkg = alias.name.split(".")[0]
                if root_pkg in _FORBIDDEN_IMPORTS:
                    raise ValueError(f"Generated test uses forbidden import: {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                root_pkg = node.module.split(".")[0]
                if root_pkg in _FORBIDDEN_IMPORTS:
                    raise ValueError(f"Generated test uses forbidden import: {node.module}")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _FORBIDDEN_CALLS:
                raise ValueError(f"Generated test calls forbidden builtin: {node.func.id}")
            if isinstance(node.func, ast.Attribute) and node.func.attr in _FORBIDDEN_CALLS:
                raise ValueError(f"Generated test calls forbidden method: {node.func.attr}")
            if isinstance(node.func, ast.Name) and node.func.id == "open":
                # Disallow file writes inside generated unit tests
                for arg in node.args[1:2]:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        if any(mode in arg.value for mode in ("w", "a", "x", "+")):
                            raise ValueError("Generated test must not write files via open()")
                for kw in node.keywords:
                    if kw.arg == "mode" and isinstance(kw.value, ast.Constant):
                        if isinstance(kw.value.value, str) and any(
                            mode in kw.value.value for mode in ("w", "a", "x", "+")
                        ):
                            raise ValueError("Generated test must not write files via open()")
