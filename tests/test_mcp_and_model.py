import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from testpilot.graph import plan
from testpilot.model import ModelClient

CONTRACT_PATH = Path(__file__).resolve().parents[1] / "examples/order.json"


def test_model_provider_contract(monkeypatch):
    contract = json.loads(CONTRACT_PATH.read_text())

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": json.dumps(contract)}}]}

    def complete(url, *, headers, json, timeout):
        assert url == "https://model.example/v1/chat/completions"
        assert headers == {"Authorization": "Bearer test-only"}
        assert json["response_format"]["type"] == "json_object"
        assert "Keep quantity between 1 and 10" in json["messages"][1]["content"]
        return Response()

    monkeypatch.setattr("testpilot.model.httpx.post", complete)
    model = ModelClient("https://model.example/v1", "test-model", "test-only")
    assert plan("Keep quantity between 1 and 10", model)["contract"] == contract


def test_mcp_stdio_exposes_plan_and_browser(tmp_path):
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

    asyncio.run(asyncio.wait_for(request(), timeout=25))
