"""Compare handwritten vs TestPilot AST+Reflection suites on pricing_engine and packaging.utils."""

from __future__ import annotations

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

import packaging
import packaging.utils

from testpilot import pricing_engine
from testpilot.code_agent import start_code_run
from testpilot.storage import write_json

BENCHMARK_DIR = Path(__file__).resolve().parent


def _run_cmd(args: list[str], cwd: Path, log: Path, *, accepted=(0,), timeout: int = 300) -> None:
    env = {**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    proc = subprocess.run(
        args,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=timeout,
    )
    log.write_text(proc.stdout, encoding="utf-8")
    if proc.returncode not in accepted:
        raise RuntimeError(f"Command failed with exit {proc.returncode}. See {log}.")


def _evaluate_isolated(
    *,
    package_name: str,
    target_rel_path: str,
    copy_package_fn,
    suite_source: str,
    result_dir: Path,
) -> dict:
    started = time.monotonic()
    result_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"testpilot-mut-{package_name}-") as tmp:
        ws = Path(tmp)
        copy_package_fn(ws)
        tests_dir = ws / "tests"
        tests_dir.mkdir()
        (tests_dir / "test_suite.py").write_text(suite_source, encoding="utf-8")
        (ws / "pyproject.toml").write_text(
            f"""
[tool.mutmut]
source_paths = ["{package_name}"]
only_mutate = ["{target_rel_path}"]
pytest_add_cli_args_test_selection = ["tests"]
also_copy = ["tests"]
""",
            encoding="utf-8",
        )
        _run_cmd(
            [
                sys.executable,
                "-m",
                "coverage",
                "run",
                "--branch",
                f"--include={target_rel_path}",
                "-m",
                "pytest",
                "-q",
                f"--junitxml={result_dir / 'pytest.xml'}",
                "tests",
            ],
            ws,
            result_dir / "pytest.log",
        )
        _run_cmd(
            [sys.executable, "-m", "coverage", "json", "-o", str(result_dir / "coverage.json")],
            ws,
            result_dir / "coverage.log",
        )
        mutmut = str(Path(sys.executable).with_name("mutmut"))
        _run_cmd(
            [mutmut, "run", "--max-children", "4"],
            ws,
            result_dir / "mutmut.log",
            accepted=(0, 2),
            timeout=360,
        )
        _run_cmd([mutmut, "export-cicd-stats"], ws, result_dir / "export.log")
        _run_cmd([mutmut, "results", "--all", "true"], ws, result_dir / "mutants.txt")
        shutil.copyfile(ws / "mutants/mutmut-cicd-stats.json", result_dir / "mutation.json")

    cov_raw = json.loads((result_dir / "coverage.json").read_text(encoding="utf-8"))
    files_map = cov_raw.get("files", {})
    cov_entry = files_map.get(target_rel_path) or next(iter(files_map.values()))
    summary = cov_entry["summary"]
    mut = json.loads((result_dir / "mutation.json").read_text(encoding="utf-8"))
    denom = sum(mut[k] for k in ("killed", "survived", "no_tests"))
    if denom <= 0:
        raise RuntimeError(f"Empty mutation denominator for {target_rel_path}")
    return {
        "line": {
            "hit": summary["covered_lines"],
            "total": summary["num_statements"],
            "rate": round(summary["covered_lines"] / max(summary["num_statements"], 1), 4),
        },
        "branch": {
            "hit": summary["covered_branches"],
            "total": summary["num_branches"],
            "rate": round(summary["covered_branches"] / max(summary["num_branches"], 1), 4),
        },
        "mutation": {
            **mut,
            "denominator": denom,
            "score": round(mut["killed"] / denom, 4),
        },
        "runtime_seconds": round(time.monotonic() - started, 3),
    }


def benchmark_pricing_engine(out_dir: Path) -> dict:
    source_path = Path(pricing_engine.__file__).resolve()
    code_bytes = source_path.read_bytes()
    run_dir = out_dir / "pricing_agent_runs"
    started = time.monotonic()
    agent_report = start_code_run(
        run_dir, source_path, module_name="testpilot.pricing_engine", max_rounds=3
    )
    gen_seconds = round(time.monotonic() - started, 3)
    gen_source = Path(agent_report["test_file"]).read_text(encoding="utf-8")
    manual_source = (BENCHMARK_DIR / "manual_pricing_suite.py").read_text(encoding="utf-8")

    def copy_pkg(ws: Path) -> None:
        pkg = ws / "testpilot"
        pkg.mkdir()
        (pkg / "__init__.py").touch()
        (pkg / "pricing_engine.py").write_bytes(code_bytes)

    manual_res = _evaluate_isolated(
        package_name="testpilot",
        target_rel_path="testpilot/pricing_engine.py",
        copy_package_fn=copy_pkg,
        suite_source=manual_source,
        result_dir=out_dir / "pricing_manual",
    )
    gen_res = _evaluate_isolated(
        package_name="testpilot",
        target_rel_path="testpilot/pricing_engine.py",
        copy_package_fn=copy_pkg,
        suite_source=gen_source,
        result_dir=out_dir / "pricing_generated",
    )
    return {
        "target": "testpilot/pricing_engine.py",
        "kind": "multi_rule_business_module",
        "loc": len(code_bytes.decode("utf-8").splitlines()),
        "source_sha256": hashlib.sha256(code_bytes).hexdigest(),
        "generation_seconds": gen_seconds,
        "reflection_iterations": agent_report["iterations"],
        "guard_all_passed": all(g["passed"] for g in agent_report["guard_reports"]),
        "suites": {"manual": manual_res, "generated": gen_res},
    }


def benchmark_packaging_utils(out_dir: Path) -> dict:
    source_path = Path(packaging.utils.__file__).resolve()
    pkg_dir = Path(packaging.__file__).resolve().parent
    code_bytes = source_path.read_bytes()
    run_dir = out_dir / "packaging_agent_runs"
    started = time.monotonic()
    agent_report = start_code_run(run_dir, source_path, module_name="packaging.utils", max_rounds=3)
    gen_seconds = round(time.monotonic() - started, 3)
    gen_source = Path(agent_report["test_file"]).read_text(encoding="utf-8")
    manual_source = (BENCHMARK_DIR / "manual_packaging_suite.py").read_text(encoding="utf-8")

    def copy_pkg(ws: Path) -> None:
        shutil.copytree(
            pkg_dir,
            ws / "packaging",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )

    manual_res = _evaluate_isolated(
        package_name="packaging",
        target_rel_path="packaging/utils.py",
        copy_package_fn=copy_pkg,
        suite_source=manual_source,
        result_dir=out_dir / "packaging_manual",
    )
    gen_res = _evaluate_isolated(
        package_name="packaging",
        target_rel_path="packaging/utils.py",
        copy_package_fn=copy_pkg,
        suite_source=gen_source,
        result_dir=out_dir / "packaging_generated",
    )
    return {
        "target": "packaging/utils.py",
        "kind": "open_source_pypa_library",
        "package_version": importlib.metadata.version("packaging"),
        "loc": len(code_bytes.decode("utf-8").splitlines()),
        "source_sha256": hashlib.sha256(code_bytes).hexdigest(),
        "generation_seconds": gen_seconds,
        "reflection_iterations": agent_report["iterations"],
        "guard_all_passed": all(g["passed"] for g in agent_report["guard_reports"]),
        "suites": {"manual": manual_res, "generated": gen_res},
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    report = {
        "schema_version": 2,
        "tools": {
            name: importlib.metadata.version(name)
            for name in ("coverage", "mutmut", "pytest", "tree-sitter", "packaging")
        },
        "targets": {
            "pricing_engine": benchmark_pricing_engine(out),
            "packaging_utils": benchmark_packaging_utils(out),
        },
    }
    write_json(out / "code-quality.json", report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
