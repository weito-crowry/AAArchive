"""Check the local MCP HTTP endpoint with the official Python SDK client."""

import asyncio
import json
import os
from typing import Any
from urllib.parse import urlunsplit

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent


def main() -> int:
    host = os.environ.get("AAARCHIVE_MCP_HOST", "127.0.0.1")
    port = int(os.environ.get("AAARCHIVE_MCP_PORT", "8765"))
    token = os.environ.get("AAARCHIVE_MCP_TOKEN", "")
    if not token:
        raise SystemExit("AAARCHIVE_MCP_TOKEN is required for the local bearer smoke")
    asyncio.run(_smoke(host, port, token))
    return 0


async def _smoke(host: str, port: int, token: str) -> None:
    authority = f"{host}:{port}" if ":" not in host else f"[{host}]:{port}"
    base_url = urlunsplit(("http", authority, "", "", ""))
    async with httpx2.AsyncClient(
        base_url=base_url,
        headers={"Authorization": f"Bearer {token}"},
        timeout=30,
        trust_env=False,
    ) as http_client:
        health = await http_client.get("/health")
        health.raise_for_status()
        async with Client(
            streamable_http_client(f"{base_url}/mcp", http_client=http_client)
        ) as client:
            listed = await client.list_tools()
            description = await client.call_tool("describe")
            if description.is_error or not description.content:
                raise RuntimeError("MCP describe call failed")
            text_content = next(
                (content for content in description.content if isinstance(content, TextContent)),
                None,
            )
            if text_content is None:
                raise RuntimeError("MCP describe call returned no text content")
            payload: dict[str, Any] = json.loads(text_content.text)
            print(
                json.dumps(
                    {
                        "health": health.json(),
                        "protocol_version": client.protocol_version,
                        "tool_count": len(listed.tools),
                        "tools": [item.name for item in listed.tools],
                        "describe_schema_version": payload.get("schema_version"),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )


if __name__ == "__main__":
    raise SystemExit(main())
