"""Run coverage.py and mutmut against independent copies of the same business source."""

import argparse
import hashlib
import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from testpilot import order_rules
from testpilot.codegen import render_unit, write_python
from testpilot.contracts import Case
from testpilot.graph import plan
from testpilot.storage import write_json

BENCHMARK_DIR = Path(__file__).resolve().parent
CONFIG = """
[tool.mutmut]
source_paths = ["testpilot"]
only_mutate = ["testpilot/order_rules.py"]
pytest_add_cli_args_test_selection = ["tests"]
also_copy = ["tests"]
"""


def run_command(args, cwd, log, *, accepted=(0,)):
    env = {**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    result = subprocess.run(
        args,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=180,
    )
    log.write_text(result.stdout, encoding="utf-8")
    if result.returncode not in accepted:
        raise RuntimeError(f"Command failed with exit {result.returncode}. See {log}.")


def evaluate(code, result_dir, suite_source):
    started = time.monotonic()
    result_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="testpilot-quality-") as temporary:
        workspace = Path(temporary)
        package = workspace / "testpilot"
        package.mkdir()
        (package / "__init__.py").touch()
        (package / "order_rules.py").write_bytes(code)
        tests = workspace / "tests"
        tests.mkdir()
        write_python(tests / "test_order.py", suite_source)
        (workspace / "pyproject.toml").write_text(CONFIG, encoding="utf-8")
        run_command(
            [
                sys.executable,
                "-m",
                "coverage",
                "run",
                "--branch",
                "--source=testpilot",
                "-m",
                "pytest",
                "-q",
                "--junitxml=" + str(result_dir / "pytest.xml"),
                "tests",
            ],
            workspace,
            result_dir / "pytest.log",
        )
        run_command(
            [sys.executable, "-m", "coverage", "json", "-o", str(result_dir / "coverage.json")],
            workspace,
            result_dir / "coverage.log",
        )
        mutmut = str(Path(sys.executable).with_name("mutmut"))
        run_command(
            [mutmut, "run", "--max-children", "2"],
            workspace,
            result_dir / "mutmut.log",
            accepted=(0, 2),
        )
        run_command([mutmut, "export-cicd-stats"], workspace, result_dir / "export.log")
        run_command([mutmut, "results", "--all", "true"], workspace, result_dir / "mutants.txt")
        shutil.copyfile(workspace / "mutants/mutmut-cicd-stats.json", result_dir / "mutation.json")

    coverage_data = json.loads((result_dir / "coverage.json").read_text())
    coverage = coverage_data["files"]["testpilot/order_rules.py"]["summary"]
    mutation = json.loads((result_dir / "mutation.json").read_text())
    denominator = sum(mutation[key] for key in ("killed", "survived", "no_tests"))
    if (
        denominator <= 0
        or sum(value for key, value in mutation.items() if key != "total") != (mutation["total"])
    ):
        raise RuntimeError("Mutation run did not produce a complete, comparable result")
    return {
        "line": {"hit": coverage["covered_lines"], "total": coverage["num_statements"]},
        "branch": {"hit": coverage["covered_branches"], "total": coverage["num_branches"]},
        "mutation": {
            **mutation,
            "denominator": denominator,
            "score": round(mutation["killed"] / denominator, 5),
        },
        "suite_runtime_seconds": round(time.monotonic() - started, 3),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    output = args.out.resolve()
    code = Path(order_rules.__file__).read_bytes()
    contract = json.loads((BENCHMARK_DIR.parent / "examples/order.json").read_text())
    started = time.monotonic()
    result = plan(contract)
    generated = render_unit([Case.model_validate(row) for row in result["cases"]])
    generation_ms = round((time.monotonic() - started) * 1000, 3)
    suites = {
        "manual": (BENCHMARK_DIR / "manual_suite.py").read_text(encoding="utf-8"),
        "generated": generated,
    }
    results = {name: evaluate(code, output / name, source) for name, source in suites.items()}
    if results["manual"]["mutation"]["total"] != results["generated"]["mutation"]["total"]:
        raise RuntimeError("The suites used different mutation populations")
    write_json(
        output / "quality.json",
        {
            "schema_version": 1,
            "source_sha256": hashlib.sha256(code).hexdigest(),
            "tools": {
                name: importlib.metadata.version(name) for name in ("coverage", "mutmut", "pytest")
            },
            "generation_ms": generation_ms,
            "generated_cases": len(result["cases"]),
            "suites": results,
        },
    )


if __name__ == "__main__":
    main()
