"""Replay labeled UI releases and measure verified repair and triage performance."""

import argparse
import platform
import time
from pathlib import Path

from testpilot.storage import write_json
from testpilot.ui import run_ui

LABELS = {
    "original": ("passed", "none", None),
    "renamed": ("healed", "script_issue", "order-cancel-v2"),
    "relocated": ("healed", "script_issue", "void-order"),
    "restyled": ("healed", "script_issue", "cancel-action-v4"),
    "ambiguous": ("failed", "script_issue", None),
    "missing": ("failed", "script_issue", None),
    "duplicate_legacy": ("failed", "script_issue", None),
    "product_bug": ("failed", "product_defect", None),
    "drift_product_bug": ("failed", "product_defect", None),
    "transient": ("passed", "environment_flake", None),
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    confusion = dict.fromkeys(("tp", "fp", "fn", "tn"), 0)
    rows = []
    for variant, (status, category, locator) in LABELS.items():
        started = time.monotonic()
        result = run_ui(variant, args.out / variant)
        proposed = result.repair.after.cancel_order.value if result.repair else None
        if proposed and proposed == locator:
            confusion["tp"] += 1
        elif proposed:
            confusion["fp"] += 1
            confusion["fn"] += int(locator is not None)
        elif locator:
            confusion["fn"] += 1
        else:
            confusion["tn"] += 1
        rows.append(
            {
                "variant": variant,
                "expected": {"status": status, "category": category, "locator": locator},
                "actual": {
                    "status": result.status,
                    "category": result.category,
                    "locator": proposed,
                },
                "initial_outcome": result.evidence[0].get("outcome"),
                "reason": result.reason,
                "seconds": round(time.monotonic() - started, 3),
                "artifact": f"{variant}/ui-result.json",
            }
        )
    tp, fp, fn = (confusion[key] for key in ("tp", "fp", "fn"))
    drift = sum(row["initial_outcome"] == "locator_missing" for row in rows)
    write_json(
        args.out / "ui-matrix.json",
        {
            "platform": platform.system(),
            "browser": "chromium",
            "rows": rows,
            "repair_confusion": confusion,
            "repair_precision": tp / (tp + fp) if tp + fp else None,
            "repair_recall": tp / (tp + fn),
            "verified_repairs_per_missing_locator": tp / drift if drift else None,
            "matched_labels": sum(row["expected"] == row["actual"] for row in rows),
        },
    )
    return int(any(row["expected"] != row["actual"] for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
