"""Run real live cloud LLM + multimodal VLM end-to-end benchmarks against TestPilot.

Requires TESTPILOT_MODEL_BASE_URL, TESTPILOT_MODEL_NAME, and TESTPILOT_MODEL_API_KEY
(optionally TESTPILOT_VLM_MODEL_NAME, defaulting to TESTPILOT_MODEL_NAME for native VLM).
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import shutil
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import packaging
import packaging.utils

from testpilot import pricing_engine
from testpilot.baseline_store import BaselineStore
from testpilot.code_agent import start_code_run
from testpilot.graph import start as start_order_run
from testpilot.live_ui import capture_green_baseline, run_live_ui
from testpilot.model import ModelClient
from testpilot.storage import write_json
from testpilot.webapp import live_demo_server

REPO_ROOT = Path(__file__).resolve().parents[1]
ORDER_MD = REPO_ROOT / "examples/order.md"
ORDER_JSON = REPO_ROOT / "examples/order.json"
PRICING_FILE = Path(pricing_engine.__file__).resolve()
PACKAGING_UTILS = Path(packaging.utils.__file__).resolve()


def _fresh_client(base: ModelClient) -> ModelClient:
    return ModelClient(
        base.url.removesuffix("/chat/completions"),
        base.model,
        base.key,
        vlm_model=base.vlm_model,
        max_schema_retries=2,
    )


def run_nl_order_experiment(base: ModelClient, out_dir: Path) -> dict:
    client = _fresh_client(base)
    md_text = ORDER_MD.read_text(encoding="utf-8")
    expected_contract = json.loads(ORDER_JSON.read_text(encoding="utf-8"))
    started = time.monotonic()
    rep = start_order_run(
        out_dir / "nl_order_runs",
        md_text,
        variant="renamed",
        review=False,
        model=client,
    )
    elapsed = round(time.monotonic() - started, 3)
    ui = rep["execution"]["ui"]
    return {
        "input_file": "examples/order.md",
        "status": rep["status"],
        "contract_exact_match": rep["contract"] == expected_contract,
        "extracted_contract": rep["contract"],
        "generated_cases": len(rep["cases"]),
        "unit_passed": rep["execution"]["unit"]["passed"],
        "ui_status": ui["status"],
        "ui_category": ui["category"],
        "ui_healed_locator": (
            ui["repair"]["after"]["cancel_order"]["value"] if ui.get("repair") else None
        ),
        "model_observation": ui.get("model_observation"),
        "elapsed_seconds": elapsed,
        "telemetry": client.snapshot_telemetry(),
    }


def run_live_code_experiment(
    base: ModelClient,
    *,
    target_path: Path,
    module_name: str,
    package_name: str,
    target_rel_path: str,
    copy_package_fn,
    out_dir: Path,
    max_rounds: int = 3,
) -> dict:
    client = _fresh_client(base)
    started = time.monotonic()
    rep = start_code_run(
        out_dir / f"agent_{target_path.stem}",
        target_path,
        module_name=module_name,
        max_rounds=max_rounds,
        model=client,
    )
    gen_elapsed = round(time.monotonic() - started, 3)

    mut_result = None
    test_file = rep.get("test_file")
    if test_file and Path(test_file).is_file() and not rep.get("failures"):
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        from benchmarks.code_quality import _evaluate_isolated

        gen_source = Path(test_file).read_text(encoding="utf-8")
        mut_result = _evaluate_isolated(
            package_name=package_name,
            target_rel_path=target_rel_path,
            copy_package_fn=copy_package_fn,
            suite_source=gen_source,
            result_dir=out_dir / f"mut_{target_path.stem}",
        )

    return {
        "target": target_rel_path,
        "module_name": module_name,
        "status": rep["status"],
        "generation_seconds": gen_elapsed,
        "iterations": rep.get("iterations", []),
        "guard_reports": rep.get("guard_reports", []),
        "guard_all_passed": all(g["passed"] for g in rep.get("guard_reports", [])),
        "remaining_failures": len(rep.get("failures", [])),
        "remaining_uncovered": len(rep.get("uncovered_branches", [])),
        "isolated_coverage_and_mutation": mut_result,
        "telemetry": client.snapshot_telemetry(),
    }


def run_live_vlm_ui_ablation(base: ModelClient, out_dir: Path) -> dict:
    client = _fresh_client(base)
    store = BaselineStore(out_dir / "baselines")
    releases = [
        ("v2_renamed_testid", "healed", "script_issue", True),
        ("v3_removed_testid_role", "healed", "script_issue", True),
        ("v4_removed_testid_input_label", "healed", "script_issue", True),
        ("v5_relocated_multi", "healed", "script_issue", True),
        ("v7_ambiguous_buttons", "failed", "script_issue", False),
        ("v8_missing_control", "failed", "script_issue", False),
        ("v9b_drift_product_bug", "failed", "product_defect", False),
    ]
    rows = []
    with live_demo_server() as url:
        capture_green_baseline(url, store, build_sha="v1_green")
        for release, exp_status, exp_cat, expect_repair in releases:
            heur = run_live_ui(url, release, store, out_dir / "heur" / release)
            vlm = run_live_ui(url, release, store, out_dir / "vlm" / release, model=client)
            heur_scores = {k: v["score"] for k, v in heur.healed_controls.items()}
            vlm_scores = {k: v["score"] for k, v in vlm.healed_controls.items()}
            rows.append(
                {
                    "release": release,
                    "expected": {
                        "status": exp_status,
                        "category": exp_cat,
                        "expect_repair": expect_repair,
                    },
                    "heuristic_only": {
                        "status": heur.status,
                        "category": heur.category,
                        "reason": heur.reason,
                        "scores": heur_scores,
                        "repair_generated": heur.repair is not None,
                    },
                    "heuristic_plus_live_vlm": {
                        "status": vlm.status,
                        "category": vlm.category,
                        "reason": vlm.reason,
                        "scores": vlm_scores,
                        "repair_generated": vlm.repair is not None,
                        "vlm_observations": vlm.model_observations,
                    },
                    "vlm_matched_expected": (
                        vlm.status == exp_status
                        and vlm.category == exp_cat
                        and (vlm.repair is not None) == expect_repair
                    ),
                }
            )
    return {
        "total_scenarios": len(rows),
        "matched_expected": sum(1 for r in rows if r["vlm_matched_expected"]),
        "false_positives": sum(
            1
            for r in rows
            if not r["expected"]["expect_repair"]
            and r["heuristic_plus_live_vlm"]["repair_generated"]
        ),
        "rows": rows,
        "telemetry": client.snapshot_telemetry(),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)

    base = ModelClient.from_env()
    if base is None:
        raise SystemExit(
            "Configure TESTPILOT_MODEL_BASE_URL, TESTPILOT_MODEL_NAME, and TESTPILOT_MODEL_API_KEY"
        )

    print(f"[1/4] Running live NL requirement workflow ({base.model})...", flush=True)
    nl_res = run_nl_order_experiment(base, out)
    print(
        f"  -> status={nl_res['status']} exact_contract={nl_res['contract_exact_match']} "
        f"ui={nl_res['ui_status']} tokens={nl_res['telemetry']['total_tokens']}",
        flush=True,
    )

    print("[2/4] Running live LLM code reflection + mutmut on pricing_engine.py...", flush=True)
    pricing_bytes = PRICING_FILE.read_bytes()

    def copy_pricing(ws: Path) -> None:
        pkg = ws / "testpilot"
        pkg.mkdir()
        (pkg / "__init__.py").touch()
        (pkg / "pricing_engine.py").write_bytes(pricing_bytes)

    pricing_res = run_live_code_experiment(
        base,
        target_path=PRICING_FILE,
        module_name="testpilot.pricing_engine",
        package_name="testpilot",
        target_rel_path="testpilot/pricing_engine.py",
        copy_package_fn=copy_pricing,
        out_dir=out,
        max_rounds=3,
    )
    print(
        f"  -> status={pricing_res['status']} rounds={len(pricing_res['iterations'])} "
        f"mut={pricing_res['isolated_coverage_and_mutation']}",
        flush=True,
    )

    print("[3/4] Running live LLM code reflection + mutmut on packaging.utils...", flush=True)
    pkg_dir = Path(packaging.__file__).resolve().parent

    def copy_pkg(ws: Path) -> None:
        shutil.copytree(
            pkg_dir,
            ws / "packaging",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )

    pkg_res = run_live_code_experiment(
        base,
        target_path=PACKAGING_UTILS,
        module_name="packaging.utils",
        package_name="packaging",
        target_rel_path="packaging/utils.py",
        copy_package_fn=copy_pkg,
        out_dir=out,
        max_rounds=3,
    )
    print(
        f"  -> status={pkg_res['status']} rounds={len(pkg_res['iterations'])} "
        f"mut={pkg_res['isolated_coverage_and_mutation']}",
        flush=True,
    )

    print(f"[4/4] Running live multimodal VLM UI ablation ({base.vlm_model})...", flush=True)
    vlm_res = run_live_vlm_ui_ablation(base, out)
    print(
        f"  -> matched={vlm_res['matched_expected']}/{vlm_res['total_scenarios']} "
        f"fp={vlm_res['false_positives']} image_tokens={vlm_res['telemetry']['image_tokens']}",
        flush=True,
    )

    summary = {
        "schema_version": 2,
        "mode": "live_cloud_api",
        "provider": "aliyun_bailian_compatible_mode",
        "model": base.model,
        "vlm_model": base.vlm_model,
        "recorded_at_utc": datetime.now(UTC).isoformat(),
        "tools": {
            name: importlib.metadata.version(name)
            for name in ("coverage", "mutmut", "pytest", "packaging")
        },
        "natural_language_order_workflow": nl_res,
        "live_llm_code_reflection": {
            "pricing_engine": pricing_res,
            "packaging_utils": pkg_res,
        },
        "live_vlm_ui_ablation": vlm_res,
    }
    write_json(out / "llm-live-benchmark.json", summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
