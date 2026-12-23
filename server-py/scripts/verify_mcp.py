"""验证社区 one-shot-ui MCP server: 列出工具 + 对真实图片调用 extract/tokens/plan"""
import asyncio
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
MCP_ENTRY = BASE / "mcp-server" / "node_modules" / "one-shot-ui" / "dist" / "mcp.mjs"

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main(image_path: str | None):
    params = StdioServerParameters(command="node", args=[str(MCP_ENTRY)])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            print("=== TOOLS ===")
            for t in tools.tools:
                print("-", t.name, "|", (t.description or "")[:100].replace("\n", " "))
                schema = t.input_schema or {}
                print("  props:", list((schema.get("properties") or {}).keys()))
            if image_path:
                for tool in ("extract", "tokens", "plan"):
                    print(f"\n=== {tool} ===")
                    result = await session.call_tool(tool, {"image_path": image_path})
                    for c in result.content:
                        text = getattr(c, "text", "")
                        print(text[:2500])
                        print(f"... [total {len(text)} chars]")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None))