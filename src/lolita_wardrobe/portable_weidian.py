"""Standalone MCP bindings for explicitly selected public Weidian cabinet entries."""

from __future__ import annotations

import asyncio
from asyncio import to_thread
from typing import Any

import httpx

from .card_format import image_data
from .wardrobe_db import CLOTHING_CATEGORIES
from .weidian_cabinet import PUBLIC_HEADERS, cabinet_id, card_key, photo_url, read_page


MAX_IMAGE_BYTES = 10 * 1024 * 1024


def _text(value: Any, limit: int) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


async def _cover_bytes(client: httpx.AsyncClient, url: str) -> bytes:
    if not photo_url(url):
        raise ValueError("图片来源无效")
    async with client.stream("GET", url, headers=PUBLIC_HEADERS) as response:
        response.raise_for_status()
        content = bytearray()
        async for part in response.aiter_bytes(65536):
            if len(content) + len(part) > MAX_IMAGE_BYTES:
                raise ValueError("商品图超过 10 MB")
            content.extend(part)
    return bytes(content)


def _selection(cabinet: str, item: dict[str, Any]) -> tuple[str, str, list[dict[str, Any]]]:
    if not isinstance(item, dict):
        raise ValueError("导入项格式无效")
    good_id = _text(item.get("good_id"), 20)
    if not good_id.isdigit() or good_id.startswith("0"):
        raise ValueError("商品编号无效")
    set_name = _text(item.get("set_name"), 100)
    parts = item.get("parts") or []
    if not isinstance(parts, list):
        raise ValueError("套装部件格式无效")
    pieces = [item, *parts]
    if not all(isinstance(piece, dict) for piece in pieces):
        raise ValueError("套装部件格式无效")
    if len(pieces) > 200 or (len(pieces) > 1 and not set_name):
        raise ValueError("套装需要名称，且每项最多 200 个部件")
    base_key = card_key(cabinet, good_id)
    slots = set()
    normalized = []
    for index, piece in enumerate(pieces):
        slot = 0
        if index:
            slot = piece.get("slot")
            if isinstance(slot, bool) or not isinstance(slot, int) or not 1 <= slot <= 199 or slot in slots:
                raise ValueError("套装部件需要唯一的 1 到 199 slot")
            slots.add(slot)
        category = _text(piece.get("category"), 20)
        if category not in CLOTHING_CATEGORIES:
            raise ValueError("请先确认每件衣物的分类")
        url = _text(piece.get("image_url"), 2048)
        if url and not photo_url(url):
            raise ValueError("商品图片来源无效")
        normalized.append({
            "key": f"{base_key}-p{slot}" if slot else base_key,
            "name": _text(piece.get("name"), 140) or None,
            "category": category,
            "package_note": _text(piece.get("package_note"), 160) or None,
            "description": _text(piece.get("description"), 800) or None,
            "image_url": url,
        })
    return good_id, set_name, normalized


def register_weidian_tools(mcp, db, ensure_init, photos) -> None:
    """Register read and explicit-import tools for public cabinet shares."""

    @mcp.tool()
    async def wardrobe_weidian_preview(share_text: str, page: int = 1) -> dict[str, Any]:
        """读取公开微店柜的一页资料。此工具只处理分享链接中的公开衣柜内容。"""
        if not 1 <= page <= 1_000_000:
            raise ValueError("页码无效")
        cid = cabinet_id(share_text)
        async with httpx.AsyncClient(timeout=12, trust_env=False) as client:
            return await read_page(client, cid, page)

    @mcp.tool()
    async def wardrobe_weidian_import(cabinet_id_value: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        """导入公开微店柜中明确选择的条目。调用者必须提交预览中确认过的名称、分类、图片和套装部件。"""
        if not cabinet_id_value.isdigit() or cabinet_id_value.startswith("0"):
            raise ValueError("柜子编号无效")
        if not 1 <= len(items) <= 20:
            raise ValueError("一次请选择 1 到 20 件商品")
        selected = [_selection(cabinet_id_value, item) for item in items]
        good_ids = [entry[0] for entry in selected]
        if len(set(good_ids)) != len(good_ids):
            raise ValueError("不能重复导入同一件商品")
        if sum(len(entry[2]) for entry in selected) > 200:
            raise ValueError("一次最多导入 200 个商品部件")
        await ensure_init()
        output = []
        async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
            for good_id, set_name, pieces in selected:
                created = []
                try:
                    staged = []
                    for piece in pieces:
                        data = {key: value for key, value in piece.items() if key in {"name", "category", "package_note", "description"}}
                        existing = await db.imported_items([piece["key"]])
                        if existing:
                            staged.append((piece["key"], data))
                            continue
                        if piece["image_url"]:
                            raw = await _cover_bytes(client, piece["image_url"])
                            media = image_data(raw)
                            data["image_path"] = await to_thread(photos.save, media, created)
                        staged.append((piece["key"], data))
                    records, inserted = await db.import_card_members(staged, set_name=set_name)
                    output.append({"good_id": good_id, "state": "added" if inserted else "existing", "items": records})
                except (OSError, httpx.HTTPError):
                    output.append({"good_id": good_id, "state": "failed", "detail": "读取资料图或保存失败"})
                except ValueError as exc:
                    output.append({"good_id": good_id, "state": "failed", "detail": str(exc)})
        return {"results": output}
