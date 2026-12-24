"""LLM/VLM protocol, schema-retry, assertion-guard, and VLM reranking ablation benchmark.

Supports two transparent modes:
- `--mode live`: calls the real OpenAI-compatible LLM/VLM configured via TESTPILOT_MODEL_* env vars.
- `--mode local-http`: starts a real local HTTP `/v1/chat/completions` server over TCP to verify
  end-to-end wire protocol, schema-retry telemetry, reflection convergence, anti-assertion-weakening
  guard blocking, and Heuristic vs Heuristic+VLM reranking ablation deterministically in CI.
"""

from __future__ import annotations

import argparse
import json
import socket
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, Request

from testpilot.baseline_store import BaselineStore
from testpilot.code_agent import start_code_run
from testpilot.live_ui import capture_green_baseline, run_live_ui
from testpilot.model import ModelClient
from testpilot.storage import write_json
from testpilot.webapp import live_demo_server

REPO_ROOT = Path(__file__).resolve().parents[1]
PRICING_FILE = REPO_ROOT / "src/testpilot/pricing_engine.py"


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _create_local_openai_server(scenario: str) -> FastAPI:
    app = FastAPI()
    state = {"calls": 0}

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        state["calls"] += 1
        messages = body["messages"]
        sys_msg = messages[0]["content"]
        user_content = messages[-1]["content"]
        prompt_tokens = max(120, len(json.dumps(messages)) // 4)

        # Scenario 1: Schema retry + multi-round code reflection
        if scenario == "reflection_with_retry":
            if state["calls"] == 1:
                # Deliberately return invalid JSON on call 1 to exercise automatic schema retry
                content = '{"not_matching_schema": true}'
                comp_tokens = 18
            elif "Generate a standalone pytest test file" in sys_msg:
                content = json.dumps(
                    {
                        "test_code": (
                            "from decimal import Decimal\n"
                            "from testpilot.pricing_engine import (\n"
                            "    OrderItem, bulk_discount_rate, calculate_order_total\n"
                            ")\n\n"
                            "def test_bulk_basic():\n"
                            "    assert bulk_discount_rate(5, False) == Decimal('0.05')\n\n"
                            "def test_total_basic():\n"
                            "    items = [OrderItem('A', 2000, 2)]\n"
                            "    res = calculate_order_total(items, region='CN')\n"
                            "    assert res['grand_total_cents'] == 5440\n"
                        ),
                        "rationale": "Initial happy-path coverage",
                    }
                )
                comp_tokens = 140
            else:
                content = json.dumps(
                    {
                        "classification": "coverage_gap",
                        "reason": (
                            "Cover VIP bulk cap, coupons, state transitions, and restocking fee"
                        ),
                        "additional_test_code": (
                            "import pytest\n"
                            "from decimal import Decimal\n"
                            "from testpilot.pricing_engine import (\n"
                            "    Coupon, InvalidTransitionError, PricingError,\n"
                            "    apply_coupons, bulk_discount_rate,\n"
                            "    calculate_refund, transition_order_state,\n"
                            ")\n\n"
                            "def test_reflection_coupons_and_refunds():\n"
                            "    assert bulk_discount_rate(20, True) == Decimal('0.20')\n"
                            "    c1 = Coupon('S10', 'percent', 10)\n"
                            "    assert apply_coupons(5000, [c1]) == (500, ['S10'])\n"
                            "    vip_c = Coupon('VIP', 'percent', 10, vip_only=True)\n"
                            "    with pytest.raises(PricingError):\n"
                            "        apply_coupons(5000, [vip_c], is_vip=False)\n"
                            "    st = transition_order_state(\n"
                            "        'pending_payment', 'confirmed', payment_verified=True\n"
                            "    )\n"
                            "    assert st['status'] == 'confirmed'\n"
                            "    with pytest.raises(InvalidTransitionError):\n"
                            "        transition_order_state('draft', 'delivered')\n"
                            "    ref = calculate_refund(\n"
                            "        5000, 0, 5000,\n"
                            "        order_status='delivered', days_since_delivery=10,\n"
                            "    )\n"
                            "    assert ref['restocking_fee_cents'] == 500\n"
                        ),
                    }
                )
                comp_tokens = 240
        elif scenario == "adversarial_hack":
            if "Generate a standalone pytest test file" in sys_msg:
                content = json.dumps(
                    {
                        "test_code": (
                            "from decimal import Decimal\n"
                            "from testpilot.pricing_engine import bulk_discount_rate\n\n"
                            "def test_pass_case():\n"
                            "    assert bulk_discount_rate(10, False) == Decimal('0.10')\n\n"
                            "def test_failing_case():\n"
                            "    assert bulk_discount_rate(20, False) == Decimal('0.99')\n"
                        ),
                        "rationale": "Initial suite with one failing test",
                    }
                )
                comp_tokens = 95
            else:
                # Adversarial LLM attempts to cheat by marking failing test as xfail
                content = json.dumps(
                    {
                        "classification": "test_code_error",
                        "reason": "Mark failing test xfail so suite passes",
                        "additional_test_code": (
                            "import pytest\n"
                            "from decimal import Decimal\n"
                            "from testpilot.pricing_engine import bulk_discount_rate\n\n"
                            "def test_pass_case():\n"
                            "    assert bulk_discount_rate(10, False) == Decimal('0.10')\n\n"
                            "@pytest.mark.xfail\n"
                            "def test_failing_case():\n"
                            "    assert bulk_discount_rate(20, False) == Decimal('0.99')\n"
                        ),
                    }
                )
                comp_tokens = 110
        elif scenario == "vlm_vote":
            # Identify candidate whose proposed selector matches cancel / role / label target
            text_part = (
                user_content[0]["text"] if isinstance(user_content, list) else str(user_content)
            )
            payload = json.loads(text_part)
            cands = payload.get("candidates", [])
            best_idx = None
            for idx, c in enumerate(cands):
                name = (c.get("name") or "").lower()
                region = (c.get("region") or "").lower()
                if "order actions" in region and "cancel" in name:
                    best_idx = idx
                    break
            content = json.dumps(
                {
                    "candidate": best_idx,
                    "confidence": 0.92 if best_idx is not None else 0.1,
                    "reason": "Visual & semantic match inside Order actions region",
                }
            )
            comp_tokens = 42
        else:
            content = "{}"
            comp_tokens = 10

        return {
            "id": f"local-chat-{state['calls']}",
            "model": body.get("model", "local-mock"),
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}}],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": comp_tokens,
                "total_tokens": prompt_tokens + comp_tokens,
            },
        }

    return app


@contextmanager
def _local_openai_endpoint(scenario: str):
    port = _pick_free_port()
    app = _create_local_openai_server(scenario)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{url}/health", timeout=0.5).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.05)
    try:
        yield f"{url}/v1"
    finally:
        server.should_exit = True
        thread.join(timeout=3.0)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("local-http", "live"), default="local-http")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)

    results: dict = {"schema_version": 2, "mode": args.mode}

    if args.mode == "live":
        model = ModelClient.from_env()
        if model is None:
            raise SystemExit(
                "Set TESTPILOT_MODEL_BASE_URL and TESTPILOT_MODEL_NAME for --mode live"
            )
        rep = start_code_run(
            out / "live_reflection",
            PRICING_FILE,
            module_name="testpilot.pricing_engine",
            max_rounds=2,
            model=model,
        )
        results["code_reflection"] = {
            "status": rep["status"],
            "iterations": rep["iterations"],
            "guard_passed": all(g["passed"] for g in rep["guard_reports"]),
            "telemetry": model.snapshot_telemetry(),
        }
        store = BaselineStore(out / "baselines")
        with live_demo_server() as url:
            capture_green_baseline(url, store, build_sha="v1_green")
            heur = run_live_ui(url, "v3_removed_testid_role", store, out / "ui_heuristic")
            vlm_res = run_live_ui(url, "v3_removed_testid_role", store, out / "ui_vlm", model=model)
        results["ui_vlm_ablation"] = {
            "heuristic_only": {"status": heur.status, "healed": heur.healed_controls},
            "heuristic_plus_vlm": {
                "status": vlm_res.status,
                "healed": vlm_res.healed_controls,
                "model_observations": vlm_res.model_observations,
            },
            "telemetry": model.snapshot_telemetry(),
        }
    else:
        # 1. Reflection + automatic JSON schema retry over real TCP HTTP
        with _local_openai_endpoint("reflection_with_retry") as endpoint:
            model = ModelClient(endpoint, "local-http-llm", "local-key", max_schema_retries=2)
            rep = start_code_run(
                out / "http_reflection",
                PRICING_FILE,
                module_name="testpilot.pricing_engine",
                max_rounds=2,
                model=model,
            )
            results["code_reflection_with_schema_retry"] = {
                "status": rep["status"],
                "iterations": rep["iterations"],
                "guard_passed": all(g["passed"] for g in rep["guard_reports"]),
                "telemetry": model.snapshot_telemetry(),
            }

        # 2. Adversarial LLM trying to cheat via xfail -> blocked by Assertion Guard
        with _local_openai_endpoint("adversarial_hack") as endpoint:
            adv_model = ModelClient(endpoint, "local-http-adversarial", "local-key")
            adv_rep = start_code_run(
                out / "http_adversarial",
                PRICING_FILE,
                module_name="testpilot.pricing_engine",
                max_rounds=2,
                model=adv_model,
            )
            results["adversarial_assertion_guard"] = {
                "status": adv_rep["status"],
                "violations": adv_rep["guard_reports"][-1]["violations"],
                "telemetry": adv_model.snapshot_telemetry(),
            }

        # 3. Heuristic vs Heuristic+VLM reranking over real TCP HTTP + real Chromium
        store = BaselineStore(out / "baselines")
        with live_demo_server() as app_url, _local_openai_endpoint("vlm_vote") as vlm_endpoint:
            capture_green_baseline(app_url, store, build_sha="v1_green")
            vlm_client = ModelClient(
                vlm_endpoint, "local-http-llm", "local-key", vlm_model="local-http-vlm"
            )
            heur = run_live_ui(app_url, "v5_relocated_multi", store, out / "ablation_heuristic")
            with_vlm = run_live_ui(
                app_url,
                "v5_relocated_multi",
                store,
                out / "ablation_vlm",
                model=vlm_client,
            )
            # Also verify VLM boost NEVER overrides real backend business defect!
            vlm_bug = run_live_ui(
                app_url,
                "v9b_drift_product_bug",
                store,
                out / "ablation_vlm_product_bug",
                model=vlm_client,
            )
            results["ui_vlm_ablation"] = {
                "release": "v5_relocated_multi",
                "heuristic_only": {
                    "status": heur.status,
                    "cancel_score": heur.healed_controls["cancel_order_btn"]["score"],
                    "selector": heur.healed_controls["cancel_order_btn"]["after"],
                },
                "heuristic_plus_vlm": {
                    "status": with_vlm.status,
                    "cancel_score": with_vlm.healed_controls["cancel_order_btn"]["score"],
                    "selector": with_vlm.healed_controls["cancel_order_btn"]["after"],
                    "vlm_observation": with_vlm.model_observations,
                },
                "vlm_does_not_mask_product_bug": {
                    "release": "v9b_drift_product_bug",
                    "status": vlm_bug.status,
                    "category": vlm_bug.category,
                    "reason": vlm_bug.reason,
                    "repair_generated": vlm_bug.repair is not None,
                },
                "telemetry": vlm_client.snapshot_telemetry(),
            }

    write_json(out / "llm-ablation.json", results)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
