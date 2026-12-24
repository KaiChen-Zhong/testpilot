import asyncio
from pathlib import Path
from uuid import uuid4

from mcp.server.fastmcp import FastMCP

from testpilot.baseline_store import BaselineStore
from testpilot.code_agent import start_code_run
from testpilot.contracts import Contract, Variant
from testpilot.graph import plan
from testpilot.live_ui import capture_green_baseline, run_live_ui
from testpilot.ui import run_ui
from testpilot.webapp import live_demo_server

app = FastMCP("TestPilot")


@app.tool(structured_output=True)
def plan_order_tests(contract: Contract) -> dict[str, object]:
    """Generate requirement-linked order cases without running a browser."""
    return plan(contract.model_dump())


@app.tool(structured_output=True)
async def replay_order_ui(variant: Variant, heal: bool = True) -> dict[str, object]:
    """Replay a bundled order UI fixture and return the evidence directory and outcome."""
    run_id = str(uuid4())
    output = Path(".testpilot/mcp").resolve() / run_id
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    result = await asyncio.to_thread(run_ui, variant, output, heal=heal)
    return {"artifacts": str(output), "result": result.model_dump(mode="json")}


@app.tool(structured_output=True)
async def analyze_and_test_python_module(
    target_file: str, module_name: str | None = None, max_rounds: int = 3
) -> dict[str, object]:
    """Run Tree-sitter AST analysis and LangGraph coverage-guided reflection on a Python module."""
    runs = Path(".testpilot/mcp_code").resolve()
    runs.mkdir(parents=True, exist_ok=True)
    report = await asyncio.to_thread(
        start_code_run,
        runs,
        Path(target_file),
        module_name=module_name,
        max_rounds=max_rounds,
    )
    return report


@app.tool(structured_output=True)
async def replay_live_checkout_ui(
    release: str = "v3_removed_testid_role", heal: bool = True
) -> dict[str, object]:
    """Replay a live HTTP checkout release against persisted SQLite green-build baselines."""
    run_id = str(uuid4())
    root = Path(".testpilot/mcp_live").resolve()
    out_dir = root / run_id
    out_dir.mkdir(parents=True, exist_ok=False, mode=0o700)
    store = BaselineStore(root / "baselines")

    def _run() -> dict[str, object]:
        with live_demo_server() as url:
            if not store.list_baselines():
                capture_green_baseline(url, store, build_sha="v1_green")
            res = run_live_ui(url, release, store, out_dir, heal=heal)
            return {"artifacts": str(out_dir), "result": res.model_dump(mode="json")}

    return await asyncio.to_thread(_run)


def main():
    app.run(transport="stdio")
