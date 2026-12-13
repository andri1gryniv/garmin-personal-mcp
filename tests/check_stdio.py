"""Launch the example Docker configuration through the official MCP client."""

import asyncio
import json
from pathlib import Path

from mcp import Client, StdioServerParameters


async def check_stdio():
    root = Path(__file__).resolve().parents[1]
    config = json.loads((root / "examples/mcp.json").read_text())["mcpServers"][
        "garmin"
    ]
    args = [
        arg.replace("/absolute/path/to/garmin-personal-mcp", str(root))
        for arg in config["args"]
    ]
    process = StdioServerParameters(
        command=config["command"],
        args=args,
        env={"GARMIN_PERSONAL_API_KEY": "offline-test"},
    )
    async with Client(process) as client:
        tools = (await client.list_tools()).tools
        assert len(tools) == 7
        assert all(
            tool.annotations.read_only_hint and tool.output_schema for tool in tools
        )
        result = await client.call_tool("get_activity_details", {"activity_id": -1})
        assert result.is_error and "offline-test" not in str(result)
        print("Docker stdio handshake, tool discovery and input validation passed.")


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(check_stdio(), timeout=45))
