"""Benchmark persisted-baseline, multi-strategy live HTTP UI self-healing across 11 releases."""

from __future__ import annotations

import argparse
import platform
import time
from pathlib import Path

from testpilot.baseline_store import BaselineStore
from testpilot.live_ui import capture_green_baseline, run_live_ui
from testpilot.storage import write_json
from testpilot.webapp import live_demo_server

EXPECTED_LABELS = {
    "v1_green": ("passed", "none", {}),
    "v2_renamed_testid": ("healed", "script_issue", {"cancel_order_btn": "testid:order-cancel-v2"}),
    "v3_removed_testid_role": (
        "healed",
        "script_issue",
        {"cancel_order_btn": "role:Cancel order"},
    ),
    "v4_removed_testid_input_label": (
        "healed",
        "script_issue",
        {"coupon_input": "label:Promo code", "apply_coupon_btn": "role:Apply promo"},
    ),
    "v5_relocated_multi": (
        "healed",
        "script_issue",
        {
            "shipping_select": "testid:delivery-tier-v2",
            "cancel_order_btn": "testid:void-order",
        },
    ),
    "v6_restyled_multi": (
        "healed",
        "script_issue",
        {
            "coupon_input": "testid:promo-code-v3",
            "shipping_select": "testid:shipping-mode-v3",
            "cancel_order_btn": "testid:cancel-action-v4",
        },
    ),
    "v7_ambiguous_buttons": ("failed", "script_issue", {}),
    "v8_missing_control": ("failed", "script_issue", {}),
    "v9_product_bug": ("failed", "product_defect", {}),
    "v9b_drift_product_bug": ("failed", "product_defect", {}),
    "v10_transient_503": ("passed", "environment_flake", {}),
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)

    store = BaselineStore(out / "baselines")
    confusion = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}
    strategies_healed: dict[str, int] = {}
    rows = []

    with live_demo_server() as base_url:
        captured = capture_green_baseline(base_url, store, build_sha="v1_green")
        for release, (exp_status, exp_cat, exp_healed) in EXPECTED_LABELS.items():
            started = time.monotonic()
            res = run_live_ui(base_url, release, store, out / release)
            actual_healed = {
                k: f"{v['after']['strategy']}:{v['after']['value']}"
                for k, v in res.healed_controls.items()
            }
            for v in res.healed_controls.values():
                st = v["after"]["strategy"]
                strategies_healed[st] = strategies_healed.get(st, 0) + 1

            if actual_healed and actual_healed == exp_healed:
                confusion["tp"] += 1
            elif actual_healed:
                confusion["fp"] += 1
                confusion["fn"] += int(bool(exp_healed))
            elif exp_healed:
                confusion["fn"] += 1
            else:
                confusion["tn"] += 1

            matched = (res.status, res.category, actual_healed) == (
                exp_status,
                exp_cat,
                exp_healed,
            )
            rows.append(
                {
                    "release": release,
                    "expected": {
                        "status": exp_status,
                        "category": exp_cat,
                        "healed": exp_healed,
                    },
                    "actual": {
                        "status": res.status,
                        "category": res.category,
                        "healed": actual_healed,
                    },
                    "reason": res.reason,
                    "matched": matched,
                    "seconds": round(time.monotonic() - started, 3),
                }
            )

    tp, fp, fn = confusion["tp"], confusion["fp"], confusion["fn"]
    summary = {
        "schema_version": 2,
        "platform": platform.system(),
        "browser": "chromium",
        "server_mode": "live_http_fastapi_uvicorn",
        "persisted_baselines": len(captured),
        "total_releases": len(rows),
        "matched_labels": sum(1 for r in rows if r["matched"]),
        "repair_confusion": confusion,
        "repair_precision": round(tp / (tp + fp), 4) if (tp + fp) else None,
        "repair_recall": round(tp / (tp + fn), 4) if (tp + fn) else None,
        "healed_controls_by_strategy": strategies_healed,
        "rows": rows,
    }
    write_json(out / "live-ui-matrix.json", summary)
    return int(summary["matched_labels"] != len(rows))


if __name__ == "__main__":
    raise SystemExit(main())
