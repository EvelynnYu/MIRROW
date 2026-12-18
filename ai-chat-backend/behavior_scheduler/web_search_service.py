"""Async web-search boundary shared with autonomous news reading."""

import asyncio

from .agent_tools_lib.src.tools.web_search_tool import WebSearchTool


async def search_for_wander(query: str) -> str:
    result = await asyncio.to_thread(WebSearchTool().run, {"query": query, "max_results": 3})
    content = result.get("content", "") if isinstance(result, dict) else ""
    if (not isinstance(content, str) or not content.strip()
            or result.get("is_error") or content.startswith("Error:")):
        raise RuntimeError(content or "搜索未返回可阅读材料")
    return content
