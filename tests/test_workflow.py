import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from testpilot.codegen import write_python
from testpilot.graph import plan

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENT = ROOT / "examples/order.json"


def run_cli(*args, env=None):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from testpilot.cli import main; raise SystemExit(main())",
            *map(str, args),
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        timeout=45,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    return json.loads(result.stdout)


def test_plan_validates_input_and_maps_edges():
    request = json.loads(REQUIREMENT.read_text())
    report = plan(request)
    assert len(report["cases"]) == 12
    points = {point["id"]: point for point in report["points"]}
    assert {point["technique"] for point in points.values()} == {
        "boundary",
        "equivalence",
        "transition",
    }
    assert all(case["clause"] == points[case["point"]]["clause"] for case in report["cases"])
    assert points["quantity-boundaries"]["inputs"] == [0, 1, 10, 11]
    with pytest.raises(ValueError, match="min_quantity"):
        plan({**request, "min_quantity": True})
    with pytest.raises(ValueError, match="at most"):
        plan({**request, "min_quantity": 20})


def test_cross_process_pause_approval_and_generated_scripts(tmp_path):
    pending = run_cli("--root", tmp_path, "run", REQUIREMENT, "--review", "--variant", "renamed")
    assert pending["status"] == "awaiting_review"
    run_id = pending["run_id"]
    assert (tmp_path / run_id / "checkpoint.sqlite").exists()
    assert not (tmp_path / run_id / "generated").exists()
    done = run_cli("--root", tmp_path, "resume", run_id, "approve")
    assert done["status"] == "completed"
    assert done["execution"]["unit"]["passed"]
    assert done["execution"]["ui"]["status"] == "healed"
    assert len(done["events"]) == 5
    assert run_cli("--root", tmp_path, "resume", run_id, "approve") == done

    proposal = done["execution"]["ui"]["repair"]
    manifest = tmp_path / "patched.json"
    manifest.write_text(json.dumps(proposal["after"]))
    generated = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", done["scripts"]["ui"]],
        capture_output=True,
        text=True,
        timeout=20,
        env={**os.environ, "TESTPILOT_VARIANT": "renamed", "TESTPILOT_LOCATORS": str(manifest)},
    )
    assert generated.returncode == 0, generated.stdout + generated.stderr


def test_cross_process_rejection(tmp_path):
    pending = run_cli("--root", tmp_path, "run", REQUIREMENT, "--review")
    report = run_cli("--root", tmp_path, "resume", pending["run_id"], "reject")
    assert report["status"] == "rejected"
    assert not (tmp_path / pending["run_id"] / "generated").exists()


def test_tree_sitter_rejects_invalid_python(tmp_path):
    with pytest.raises(ValueError, match="Tree-sitter"):
        write_python(tmp_path / "test_bad.py", "def invalid(:\n")
    assert not (tmp_path / "test_bad.py").exists()
