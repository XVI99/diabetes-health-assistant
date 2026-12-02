# 第7阶段实现；对应讲解见 doc/07 阶段教程。
"""A real stdio MCP client; pass JSON arguments from a file instead of shell escaping."""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from diabetes_platform.core.config import ROOT


async def main(args):
    load_dotenv(ROOT / ".env", override=False, interpolate=False)
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "diabetes_platform.infrastructure.mcp.server"],
        env=dict(os.environ),
        cwd=ROOT,
    )
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write, read_timeout_seconds=130) as session:
            await session.initialize()
            if args.tool:
                arguments = (
                    json.loads(args.arguments.read_text(encoding="utf-8"))
                    if args.arguments
                    else {}
                )
                result = await session.call_tool(args.tool, arguments)
            else:
                result = await session.list_tools()
            print(
                json.dumps(
                    result.model_dump(mode="json", by_alias=True),
                    ensure_ascii=False,
                    indent=2,
                )
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--tool",
        choices=[
            "get_schema",
            "query_analytics",
            "search_knowledge",
            "attribute_metric",
            "get_run",
            "assess_health",
            "search_graph",
            "get_overview",
            "cancel_run",
        ],
    )
    parser.add_argument("--arguments", type=Path)
    asyncio.run(main(parser.parse_args()))
