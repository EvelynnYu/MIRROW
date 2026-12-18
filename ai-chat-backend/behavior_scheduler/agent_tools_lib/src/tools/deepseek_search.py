"""DeepSeek standalone Search API; independent of the conversation model."""

import os
import logging
import time

import requests

logger = logging.getLogger(__name__)


def search(query: str, count: int, fetch_pages: int) -> dict:
    if not isinstance(query, str) or not query.strip() or len(query) > 128:
        return _error("搜索词须为 1–128 个字符，请缩短搜索词后再试。")
    key = (os.getenv("DEEPSEEK_SEARCH_API_KEY") or os.getenv("DEEPSEEK_API_KEY") or "").strip()
    if not key:
        return _error("DeepSeek 官方搜索尚未配置 API Key。")
    started = time.monotonic()
    try:
        response = requests.post(
            "https://api.deepseek.com/v1/tools/search",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={"query": query, "count": count, "need_content": fetch_pages > 0},
            timeout=(5, 25),
            allow_redirects=False,
        )
        if response.status_code != 200:
            return _error(f"DeepSeek 搜索失败（HTTP {response.status_code}）。")
        data = response.json()
        results = data.get("results") if isinstance(data, dict) else None
        logger.info("DeepSeek Search HTTP=200 results=%s elapsed_ms=%d",
                    len(results) if isinstance(results, list) else "invalid",
                    (time.monotonic() - started) * 1000)
        if not isinstance(results, list):
            return _error("DeepSeek 搜索返回结构异常。")
        if not results:
            return _error("DeepSeek 未找到匹配网页，本次没有取得可阅读材料。")
        lines, blocks = [], []
        for index, item in enumerate(results[:count], 1):
            if not isinstance(item, dict) or not isinstance(item.get("url"), str):
                return _error("DeepSeek 搜索结果缺少网页来源。")
            title, url = str(item.get("title") or ""), item["url"]
            lines.extend([f"{index}. {title}", f"   URL: {url}"])
            if item.get("date"):
                lines.append(f"   发布时间: {item['date']}")
            snippet = str(item.get("snippet") or item.get("summary") or "").strip()
            if snippet:
                lines.append(f"   {snippet[:200]}")
            body = str(item.get("content") or "").strip()
            if body and len(blocks) < fetch_pages:
                blocks.append(f"【正文摘录】{title}\nURL: {url}\n{body}")
        content = "\n".join(lines)
        if blocks:
            content += "\n\n以下是页面正文：\n\n" + "\n\n".join(blocks)
        return {"type": "tool_response", "content": content, "provider": "deepseek"}
    except (requests.RequestException, ValueError):
        # Exception text and provider bodies may contain credentials/request details.
        return _error("DeepSeek 搜索连接失败、超时或返回格式异常。")


def _error(message: str) -> dict:
    logger.warning("%s", message)
    return {"type": "tool_response", "content": f"Error: {message}",
            "is_error": True, "provider": "deepseek"}
