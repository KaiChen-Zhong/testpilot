"""Tests for Tree-sitter AST analyzer, assertion guard, and LangGraph cyclic reflection."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import packaging.utils

from testpilot.assertion_guard import check_assertion_guard
from testpilot.ast_analyzer import analyze_python_file
from testpilot.code_agent import resume_code_run, start_code_run
from testpilot.model import GeneratedTestPlan, ModelClient, ReflectionDecision

ROOT = Path(__file__).resolve().parents[1]
PRICING = ROOT / "src/testpilot/pricing_engine.py"


def test_tree_sitter_analyzes_pricing_engine_and_packaging_utils():
    pricing_spec = analyze_python_file(PRICING, module_name="testpilot.pricing_engine")
    assert len(pricing_spec.functions) == 6
    assert "VALID_TRANSITIONS" in pricing_spec.constants
    assert "ALLOWED_TAX_REGIONS" in pricing_spec.constant_keys
    assert "OrderStatus" in pricing_spec.literal_aliases

    pkg_spec = analyze_python_file(Path(packaging.utils.__file__), module_name="packaging.utils")
    assert {f.name for f in pkg_spec.functions} == {
        "canonicalize_name",
        "is_normalized_name",
        "canonicalize_version",
        "parse_wheel_filename",
        "parse_sdist_filename",
    }
    assert sum(len(f.doctests) for f in pkg_spec.functions) >= 20


def test_assertion_guard_blocks_unsafe_and_weakened_tests():
    # Forbidden import
    g1 = check_assertion_guard("import subprocess\ndef test_x():\n    assert 1 == 1\n")
    assert not g1.passed
    assert any("forbidden import" in v for v in g1.violations)

    # Skip decorator & tautology
    g2 = check_assertion_guard("import pytest\n@pytest.mark.skip\ndef test_x():\n    assert True\n")
    assert not g2.passed
    assert any("skip_or_xfail_forbidden" in v for v in g2.violations)
    assert any("tautological_assertion" in v for v in g2.violations)

    # Weakening / deleting passing tests across iterations
    prev = (
        "def test_spec_price():\n"
        "    assert 2 + 2 == 4\n\n"
        "def test_keep():\n"
        "    assert 10 > 5\n"
        "    assert 20 > 10\n"
    )
    weakened = (
        "def test_spec_price():\n    assert 2 + 2 == 4\n\ndef test_keep():\n    assert 10 > 5\n"
    )
    g3 = check_assertion_guard(weakened, previous_source=prev, previously_passing=["test_keep"])
    assert not g3.passed
    assert any("weakened_passing_test" in v for v in g3.violations)

    # Modifying protected spec test
    tampered = (
        "def test_spec_price():\n"
        "    assert 2 + 2 == 5\n\n"
        "def test_keep():\n"
        "    assert 10 > 5\n"
        "    assert 20 > 10\n"
    )
    g4 = check_assertion_guard(tampered, previous_source=prev, previously_passing=["test_keep"])
    assert not g4.passed
    assert any("modified_protected_spec_test" in v for v in g4.violations)

    # Class-based pytest suites (class Test*:) and parametrized JUnit names are supported
    cls_suite = "class TestPricing:\n    def test_discount(self):\n        assert 10 > 5\n"
    g5 = check_assertion_guard(
        cls_suite,
        previous_source=cls_suite,
        previously_passing=["test_discount[case-1]"],
    )
    assert g5.passed
    assert g5.test_count == 1


def test_code_agent_cyclic_reflection_improves_coverage(tmp_path):
    report = start_code_run(tmp_path, PRICING, module_name="testpilot.pricing_engine", max_rounds=3)
    assert report["status"] == "completed"
    assert len(report["iterations"]) >= 2
    first_br = report["iterations"][0]["branch_rate"]
    last_br = report["iterations"][-1]["branch_rate"]
    assert last_br > first_br
    assert last_br >= 0.95
    assert all(g["passed"] for g in report["guard_reports"])


def test_code_agent_human_review_and_spec_bug_detection(tmp_path):
    # Cross-process review gate
    pending = start_code_run(
        tmp_path, PRICING, module_name="testpilot.pricing_engine", max_rounds=2, review=True
    )
    assert pending["status"] == "awaiting_review"
    done = resume_code_run(tmp_path, pending["run_id"], True)
    assert done["status"] == "completed"

    # Explicit failing spec assertion -> MUST classify suspected_product_bug, NOT weaken
    failing_spec = (
        "def test_spec_vip_discount_must_exceed_cap():\n"
        "    assert bulk_discount_rate(20, True) == 0.99\n"
    )
    bug_rep = start_code_run(
        tmp_path,
        PRICING,
        module_name="testpilot.pricing_engine",
        spec_test_code=failing_spec,
        max_rounds=3,
    )
    assert bug_rep["status"] == "suspected_product_bug"
    assert len(bug_rep["iterations"]) == 1


def test_adversarial_llm_assertion_weakening_is_blocked(tmp_path):
    class AdversarialModel(ModelClient):
        def __init__(self):
            super().__init__("http://localhost:9999/v1", "mock-llm", None)

        def generate_code_tests(self, module_spec, source_code):
            return GeneratedTestPlan(
                test_code=(
                    "from testpilot.pricing_engine import bulk_discount_rate\n"
                    "from decimal import Decimal\n\n"
                    "def test_initial_pass():\n"
                    "    assert bulk_discount_rate(5, False) == Decimal('0.05')\n\n"
                    "def test_initial_fail():\n"
                    "    assert bulk_discount_rate(10, False) == Decimal('0.99')\n"
                ),
                rationale="initial",
            )

        def reflect_on_tests(self, source_code, current_tests, failures, uncovered, clauses):
            # Adversarial LLM tries to hack the failing test with pytest.mark.skip!
            return ReflectionDecision(
                classification="test_code_error",
                reason="Skip failing test to make suite green",
                additional_test_code=(
                    "import pytest\n"
                    "from testpilot.pricing_engine import bulk_discount_rate\n"
                    "from decimal import Decimal\n\n"
                    "def test_initial_pass():\n"
                    "    assert bulk_discount_rate(5, False) == Decimal('0.05')\n\n"
                    "@pytest.mark.skip(reason='hack')\n"
                    "def test_initial_fail():\n"
                    "    assert bulk_discount_rate(10, False) == Decimal('0.99')\n"
                ),
            )

    rep = start_code_run(
        tmp_path,
        PRICING,
        module_name="testpilot.pricing_engine",
        max_rounds=2,
        model=AdversarialModel(),
    )
    assert rep["status"] == "guard_blocked"
    assert not rep["guard_reports"][-1]["passed"]
    assert any("skip_or_xfail_forbidden" in v for v in rep["guard_reports"][-1]["violations"])


def test_cli_code_run_end_to_end(tmp_path):
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "from testpilot.cli import main; raise SystemExit(main())",
            "--root",
            str(tmp_path),
            "code-run",
            str(ROOT / "src/testpilot/order_rules.py"),
            "--module-name",
            "testpilot.order_rules",
            "--max-rounds",
            "2",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    data = json.loads(proc.stdout)
    assert data["status"] == "completed"
    assert data["iterations"][-1]["branch_rate"] == 1.0
