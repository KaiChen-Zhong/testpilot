import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from testpilot.graph import plan
from testpilot.model import ModelClient

CONTRACT_PATH = Path(__file__).resolve().parents[1] / "examples/order.json"


def test_model_provider_contract_and_schema_retry(monkeypatch):
    contract = json.loads(CONTRACT_PATH.read_text())
    attempts = {"count": 0}

    class Response:
        def __init__(self, body):
            self._body = body

        def raise_for_status(self):
            return None

        def json(self):
            return self._body

    def complete(url, *, headers, json: dict, timeout):
        assert url == "https://model.example/v1/chat/completions"
        assert headers == {"Authorization": "Bearer test-only"}
        assert json["response_format"]["type"] == "json_object"
        attempts["count"] += 1
        if attempts["count"] == 1:
            # First response violates schema -> client must auto-retry with error feedback
            return Response(
                {
                    "choices": [{"message": {"content": '{"bad": true}'}}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 20, "total_tokens": 140},
                }
            )
        return Response(
            {
                "choices": [{"message": {"content": __import__("json").dumps(contract)}}],
                "usage": {"prompt_tokens": 180, "completion_tokens": 60, "total_tokens": 240},
            }
        )

    monkeypatch.setattr("testpilot.model.httpx.post", complete)
    model = ModelClient("https://model.example/v1", "test-model", "test-only", max_schema_retries=1)
    assert plan("Keep quantity between 1 and 10", model)["contract"] == contract
    tel = model.snapshot_telemetry()
    assert tel["calls"] == 2
    assert tel["schema_retries"] == 1
    assert tel["total_tokens"] == 380
    assert tel["estimated_cost_usd"] > 0


def test_mcp_stdio_exposes_all_tools(tmp_path):
    async def request():
        parameters = StdioServerParameters(
            command=sys.executable,
            args=["-c", "from testpilot.mcp_server import main; main()"],
            cwd=str(tmp_path),
        )
        async with stdio_client(parameters) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                assert {tool.name for tool in tools.tools} == {
                    "plan_order_tests",
                    "replay_order_ui",
                    "analyze_and_test_python_module",
                    "replay_live_checkout_ui",
                }
                planned = await session.call_tool(
                    "plan_order_tests", {"contract": json.loads(CONTRACT_PATH.read_text())}
                )
                assert not planned.isError
                assert len(planned.structuredContent["cases"]) == 12
                replayed = await session.call_tool("replay_order_ui", {"variant": "renamed"})
                assert not replayed.isError
                result = replayed.structuredContent
                assert result["result"]["status"] == "healed"
                assert (Path(result["artifacts"]) / "repair.json").is_file()

    asyncio.run(asyncio.wait_for(request(), timeout=30))
