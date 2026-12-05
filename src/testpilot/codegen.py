from pathlib import Path

import tree_sitter_python
from tree_sitter import Language, Parser

from testpilot.contracts import Case, Contract
from testpilot.planning import expected_cancel
from testpilot.storage import write_text


def write_python(path: Path, source: str) -> None:
    parser = Parser(Language(tree_sitter_python.language()))
    if parser.parse(source.encode("utf-8")).root_node.has_error:
        raise ValueError("Generated script failed Tree-sitter syntax validation")
    write_text(path, source)


def render_unit(cases: list[Case]) -> str:
    values = ",\n".join(
        f"    pytest.param({case.operation!r}, {case.input!r}, {case.expected!r}, id={case.id!r})"
        for case in cases
    )
    return (
        "import pytest\n"
        "from testpilot.order_rules import cancel_order, create_order\n\n\n"
        "@pytest.mark.parametrize(('operation', 'value', 'expected'), [\n"
        f"{values}\n"
        "])\n"
        "def test_order_requirement(operation, value, expected):\n"
        "    functions = {'create_order': create_order, 'cancel_order': cancel_order}\n"
        "    assert functions[operation](value) == expected\n"
    )


def render_ui(contract: Contract) -> str:
    return (
        "import os\n"
        "from pathlib import Path\n"
        "from testpilot.ui import load_manifest, run_ui\n\n\n"
        "def test_cancel_order_in_browser(tmp_path):\n"
        "    manifest_path = os.environ.get('TESTPILOT_LOCATORS')\n"
        "    manifest = load_manifest(Path(manifest_path)) if manifest_path else None\n"
        "    result = run_ui(os.environ.get('TESTPILOT_VARIANT', 'original'), tmp_path,\n"
        f"                    expected={expected_cancel(contract, 'confirmed')!r},\n"
        "                    manifest=manifest, heal=False)\n"
        "    assert result.status == 'passed', result.model_dump()\n"
    )


def generate_scripts(target: Path, contract: Contract, cases: list[Case]) -> dict:
    unit = target / "test_generated_order.py"
    ui = target / "test_generated_ui.py"
    write_python(unit, render_unit(cases))
    write_python(ui, render_ui(contract))
    return {"unit": str(unit), "ui": str(ui), "syntax": "tree-sitter-python"}
