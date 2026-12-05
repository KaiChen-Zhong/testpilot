import asyncio
from pathlib import Path
from uuid import uuid4

from mcp.server.fastmcp import FastMCP

from testpilot.contracts import Contract, Variant
from testpilot.graph import plan
from testpilot.ui import run_ui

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


def main():
    app.run(transport="stdio")
