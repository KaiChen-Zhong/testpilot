"""Tests for persisted UI baselines, live HTTP multi-control healing, and FastAPI control plane."""

from __future__ import annotations

from fastapi.testclient import TestClient

from testpilot.baseline_store import BaselineStore
from testpilot.live_ui import capture_green_baseline, run_live_ui
from testpilot.server import create_server
from testpilot.webapp import live_demo_server


def test_live_http_persisted_baseline_and_multi_strategy_healing(tmp_path):
    store = BaselineStore(tmp_path / "baselines")
    with live_demo_server() as base_url:
        records = capture_green_baseline(base_url, store, build_sha="build-001")
        assert len(records) == 4
        assert len(store.list_baselines()) == 4

        # Release where data-testid is completely removed -> heals to role+name
        role_res = run_live_ui(base_url, "v3_removed_testid_role", store, tmp_path / "r_role")
        assert role_res.status == "healed"
        assert role_res.healed_controls["cancel_order_btn"]["after"]["strategy"] == "role"
        assert role_res.healed_controls["cancel_order_btn"]["baseline_build"] == "build-001"

        # Release where BOTH input and button lost data-testid -> multi-control healing
        multi_res = run_live_ui(
            base_url, "v4_removed_testid_input_label", store, tmp_path / "r_multi"
        )
        assert multi_res.status == "healed"
        assert multi_res.healed_controls["coupon_input"]["after"]["strategy"] == "label"
        assert multi_res.healed_controls["apply_coupon_btn"]["after"]["strategy"] == "role"

        # Negative controls: ambiguous, missing, drift+product_bug, transient 503
        amb = run_live_ui(base_url, "v7_ambiguous_buttons", store, tmp_path / "r_amb")
        assert amb.status == "failed" and amb.repair is None

        miss = run_live_ui(base_url, "v8_missing_control", store, tmp_path / "r_miss")
        assert miss.status == "failed" and miss.repair is None

        bug = run_live_ui(base_url, "v9b_drift_product_bug", store, tmp_path / "r_bug")
        assert bug.status == "failed" and bug.category == "product_defect" and bug.repair is None

        flake = run_live_ui(base_url, "v10_transient_503", store, tmp_path / "r_flake")
        assert flake.status == "passed" and flake.category == "environment_flake"


def test_fastapi_control_plane_review_dashboard_and_security(tmp_path):
    app = create_server(tmp_path / "data")
    client = TestClient(app)

    assert client.get("/health").status_code == 200
    assert "TestPilot QA Control Plane" in client.get("/").text

    # Trigger order workflow with review gate -> approve via HTTP API
    req_body = {
        "requirement": {
            "title": "Order Policy",
            "min_quantity": 1,
            "max_quantity": 10,
            "cancel_from": ["confirmed"],
            "cancelled_is_idempotent": True,
            "quantity_clause": "ORD-QTY",
            "cancel_clause": "ORD-CANCEL",
        },
        "variant": "renamed",
        "review": True,
    }
    started = client.post("/api/runs/order", json=req_body)
    assert started.status_code == 200
    run_id = started.json()["run_id"]
    assert started.json()["status"] == "awaiting_review"

    resumed = client.post(f"/api/runs/{run_id}/review", json={"decision": "approve"})
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "completed"

    # Trigger live HTTP replay via dashboard API
    live = client.post(
        "/api/ui/live-replay", json={"release": "v3_removed_testid_role", "heal": True}
    )
    assert live.status_code == 200
    live_data = live.json()
    assert live_data["status"] == "healed"
    live_id = live_data["run_id"]

    # Artifact serving works for real PNG and blocks path traversal
    assert client.get(f"/api/artifacts/{live_id}/initial/before.png").status_code == 200
    assert client.get(f"/api/artifacts/{live_id}/../../etc/passwd").status_code == 404

    metrics = client.get("/api/metrics").json()
    assert metrics["total_runs"] == 2
    assert metrics["healed_runs"] == 2
    assert metrics["persisted_baselines"] == 4
