"""FastAPI control plane and interactive Web review/evidence dashboard for TestPilot."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from testpilot.baseline_store import BaselineStore
from testpilot.code_agent import resume_code_run, start_code_run
from testpilot.contracts import Variant
from testpilot.graph import resume as resume_order_run
from testpilot.graph import start as start_order_run
from testpilot.live_ui import capture_green_baseline, run_live_ui
from testpilot.model import ModelClient
from testpilot.storage import write_json
from testpilot.webapp import LIVE_RELEASES, live_demo_server


class OrderRunRequest(BaseModel):
    requirement: dict | str
    variant: Variant = "renamed"
    review: bool = False


class CodeRunRequest(BaseModel):
    target_file: str = "src/testpilot/pricing_engine.py"
    module_name: str | None = "testpilot.pricing_engine"
    max_rounds: int = Field(default=3, ge=1, le=5)
    review: bool = False
    spec_clauses: list[str] = Field(default_factory=list)


class ReviewRequest(BaseModel):
    decision: Literal["approve", "reject"]


class LiveReplayRequest(BaseModel):
    release: str = "v3_removed_testid_role"
    heal: bool = True
    base_url: str | None = None


_DASHBOARD_PATH = Path(__file__).with_name("dashboard.html")


def _read_run_report(run_dir: Path) -> dict | None:
    for fname in ("report.json", "live-ui-result.json"):
        candidate = run_dir / fname
        if candidate.is_file():
            data = json.loads(candidate.read_text(encoding="utf-8"))
            data.setdefault("run_id", run_dir.name)
            if "kind" not in data:
                data["kind"] = "live_ui" if fname == "live-ui-result.json" else "order"
            return data
    return None


def create_server(data_root: Path = Path(".testpilot")) -> FastAPI:
    root = data_root.resolve()
    runs_dir = root / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    baseline_store = BaselineStore(root / "baselines")

    app = FastAPI(title="TestPilot QA Control Plane", version="0.2.0")

    @app.get("/health")
    def health():
        return {"status": "ok", "version": "0.2.0", "data_root": str(root)}

    @app.get("/", response_class=HTMLResponse)
    def dashboard():
        return HTMLResponse(_DASHBOARD_PATH.read_text(encoding="utf-8"))

    @app.get("/api/baselines")
    def list_baselines():
        return baseline_store.list_baselines()

    @app.get("/api/runs")
    def list_runs():
        items = []
        if runs_dir.is_dir():
            for child in sorted(runs_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
                if not child.is_dir():
                    continue
                rep = _read_run_report(child)
                if not rep:
                    continue
                kind = rep.get("kind", "order")
                summary = ""
                if kind == "code_agent":
                    iters = rep.get("iterations") or []
                    last_br = f"{iters[-1]['branch_rate'] * 100:.1f}%" if iters else "n/a"
                    summary = f"{rep.get('module_name', '')} ({len(iters)} rounds, br={last_br})"
                elif kind == "live_ui":
                    summary = f"{rep.get('release', '')} · {rep.get('category', '')}"
                else:
                    summary = f"variant={rep.get('variant', '')}"
                items.append(
                    {
                        "run_id": rep["run_id"],
                        "kind": kind,
                        "status": rep.get("status", "unknown"),
                        "summary": summary,
                    }
                )
        return items

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str):
        try:
            uid = str(UUID(run_id))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid run_id UUID") from exc
        run_dir = runs_dir / uid
        rep = _read_run_report(run_dir)
        if rep is None:
            raise HTTPException(status_code=404, detail="Run not found")
        return rep

    @app.post("/api/runs/order")
    def create_order_run(req: OrderRunRequest):
        model = ModelClient.from_env()
        try:
            rep = start_order_run(runs_dir, req.requirement, req.variant, req.review, model=model)
            rep["kind"] = "order"
            write_json(runs_dir / rep["run_id"] / "report.json", rep)
            return rep
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/runs/code")
    def create_code_run(req: CodeRunRequest):
        target = Path(req.target_file)
        if not target.is_file():
            raise HTTPException(status_code=400, detail=f"Target file not found: {req.target_file}")
        model = ModelClient.from_env()
        try:
            return start_code_run(
                runs_dir,
                target,
                module_name=req.module_name,
                spec_clauses=req.spec_clauses,
                max_rounds=req.max_rounds,
                review=req.review,
                model=model,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/runs/{run_id}/review")
    def review_run(run_id: str, req: ReviewRequest):
        try:
            uid = str(UUID(run_id))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid run_id UUID") from exc
        run_dir = runs_dir / uid
        rep = _read_run_report(run_dir)
        if rep is None:
            raise HTTPException(status_code=404, detail="Run not found")
        model = ModelClient.from_env()
        approved = req.decision == "approve"
        try:
            if rep.get("kind") == "code_agent":
                return resume_code_run(runs_dir, uid, approved, model=model)
            res = resume_order_run(runs_dir, uid, approved, model=model)
            res["kind"] = "order"
            write_json(run_dir / "report.json", res)
            return res
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/ui/live-replay")
    def live_replay(req: LiveReplayRequest):
        if req.release not in LIVE_RELEASES:
            raise HTTPException(status_code=400, detail=f"Unknown release: {req.release}")
        run_id = str(uuid4())
        run_dir = runs_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=False, mode=0o700)
        model = ModelClient.from_env()

        def _execute(url: str) -> dict:
            if not baseline_store.list_baselines():
                capture_green_baseline(url, baseline_store, build_sha="v1_green")
            res = run_live_ui(url, req.release, baseline_store, run_dir, heal=req.heal, model=model)
            payload = res.model_dump(mode="json")
            payload["run_id"] = run_id
            payload["kind"] = "live_ui"
            write_json(run_dir / "live-ui-result.json", payload)
            return payload

        if req.base_url:
            return _execute(req.base_url)
        with live_demo_server() as url:
            return _execute(url)

    @app.get("/api/metrics")
    def metrics():
        total = awaiting = healed = guard_blocked = bug_suspected = 0
        branch_rates: list[float] = []
        total_tokens = 0
        total_cost = 0.0
        if runs_dir.is_dir():
            for child in runs_dir.iterdir():
                if not child.is_dir():
                    continue
                rep = _read_run_report(child)
                if not rep:
                    continue
                total += 1
                st = rep.get("status")
                if st == "awaiting_review":
                    awaiting += 1
                ui_status = rep.get("execution", {}).get("ui", {}).get("status")
                if st == "healed" or ui_status == "healed":
                    healed += 1
                if st == "guard_blocked":
                    guard_blocked += 1
                if st == "suspected_product_bug":
                    bug_suspected += 1
                iters = rep.get("iterations") or []
                if iters:
                    branch_rates.append(float(iters[-1].get("branch_rate", 0.0)))
                tel = rep.get("llm_telemetry") or {}
                total_tokens += int(tel.get("total_tokens", 0))
                total_cost += float(tel.get("estimated_cost_usd", 0.0))
        return {
            "total_runs": total,
            "awaiting_review": awaiting,
            "healed_runs": healed,
            "guard_blocked_runs": guard_blocked,
            "suspected_product_bug_runs": bug_suspected,
            "avg_final_branch_coverage": (
                round(sum(branch_rates) / len(branch_rates), 4) if branch_rates else None
            ),
            "persisted_baselines": len(baseline_store.list_baselines()),
            "llm_total_tokens": total_tokens,
            "llm_estimated_cost_usd": round(total_cost, 6),
        }

    @app.get("/api/artifacts/{run_id}/{rel_path:path}")
    def get_artifact(run_id: str, rel_path: str):
        try:
            uid = str(UUID(run_id))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid run_id UUID") from exc
        run_dir = (runs_dir / uid).resolve()
        target = (run_dir / rel_path).resolve()
        if not target.is_relative_to(run_dir) or not target.is_file():
            raise HTTPException(status_code=404, detail="Artifact not found")
        return FileResponse(target)

    return app
