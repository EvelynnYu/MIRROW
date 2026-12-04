"""Standalone MCP bindings for optional image import and visual outfit review."""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import math
import os
from asyncio import to_thread
from pathlib import Path
from typing import Any

import httpx

from PIL import Image

from .card_format import MAX_BYTES, image_data
from .image_covers import prefer_matching_originals
from .image_import import MAX_IMAGES, normalize_preview, parse_commit_cards, vision_prompt
from .persona_review_mvp import review_outfit


def _vision_settings() -> tuple[str, str, str]:
    key = os.environ.get("LOLITA_WARDROBE_VISION_KEY", "").strip()
    url = os.environ.get("LOLITA_WARDROBE_VISION_URL", "").strip()
    model = os.environ.get("LOLITA_WARDROBE_VISION_MODEL", "").strip()
    if not all((key, url, model)):
        raise ValueError(
            "图片识别和视觉点评需要设置 LOLITA_WARDROBE_VISION_KEY、"
            "LOLITA_WARDROBE_VISION_URL 和 LOLITA_WARDROBE_VISION_MODEL"
        )
    return key, url, model


def _decode_image(encoded: str) -> tuple[bytes, str, str]:
    if not isinstance(encoded, str) or not encoded:
        raise ValueError("图片必须是 base64 字符串")
    value = encoded
    if encoded.startswith("data:"):
        header, separator, value = encoded.partition(",")
        if not separator or ";base64" not in header.lower():
            raise ValueError("图片 data URL 格式无效")
    if len(value) > 4 * ((MAX_BYTES + 2) // 3):
        raise ValueError("单张资料图超过 10 MB")
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("图片 base64 编码无效") from exc
    return image_data(raw)


def _data_url(data: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _draft_id(draft: dict[str, Any], images: list[tuple[bytes, str, str]]) -> str:
    source_indexes = draft.get("source_indices") or []
    fingerprint = {
        "draft": draft,
        "source_hashes": [hashlib.sha256(images[index][0]).hexdigest() for index in source_indexes],
    }
    return hashlib.sha256(json.dumps(fingerprint, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:32]


async def _image_drafts(images: list[tuple[bytes, str, str]]) -> dict[str, Any]:
    key, url, model = _vision_settings()
    content: list[dict[str, Any]] = [{"type": "text", "text": vision_prompt(len(images))}]
    for index, (data, _extension, mime) in enumerate(images):
        content.append({"type": "text", "text": f"来源图 {index}"})
        content.append({"type": "image_url", "image_url": {"url": _data_url(data, mime)}})
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "你是严谨的 Lolita 衣柜整理助手。只返回有效 JSON。"},
            {"role": "user", "content": content},
        ],
        "response_format": {"type": "json_object"},
        "max_tokens": 2800,
    }
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=75) as client:
            response = await client.post(url, headers={"Authorization": f"Bearer {key}"}, json=payload)
            response.raise_for_status()
        choice = response.json()["choices"][0]
    except httpx.HTTPError as exc:
        raise ValueError("图片识别服务请求未完成，请核对本机配置") from exc
    except (IndexError, KeyError, ValueError, TypeError) as exc:
        raise ValueError("图片识别服务返回格式不完整") from exc
    if choice.get("finish_reason") == "length":
        raise ValueError("图片识别结果不完整，请减少图片后重试")
    result = normalize_preview(choice["message"].get("content") or "", len(images))
    prefer_matching_originals(result["drafts"], [data for data, _extension, _mime in images])
    for draft in result["drafts"]:
        draft["id"] = _draft_id(draft, images)
    return result


def _box(value: Any) -> tuple[float, float, float, float] | None:
    if not isinstance(value, list) or len(value) != 4:
        return None
    try:
        box = tuple(float(part) for part in value)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(part) and 0 <= part <= 1 for part in box):
        return None
    return box if box[0] < box[2] and box[1] < box[3] else None


def _selected_image(card: dict[str, Any], images: list[tuple[bytes, str, str]]) -> tuple[bytes, str, str] | None:
    index = card.get("photo_index")
    kind = card.get("photo_kind")
    if index is None and kind in {"", "none", None}:
        return None
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(images):
        raise ValueError("服装卡引用的封面图不存在")
    data, extension, mime = images[index]
    if kind == "original":
        return data, extension, mime
    if kind != "screenshot":
        raise ValueError("封面类型须为 original、screenshot 或 none")
    box = _box(card.get("photo_box"))
    if box is None:
        raise ValueError("截图封面需要有效的 photo_box 裁剪范围")
    with Image.open(io.BytesIO(data)) as source:
        width, height = source.size
        left, top, right, bottom = (round(box[0] * width), round(box[1] * height), round(box[2] * width), round(box[3] * height))
        if right <= left or bottom <= top:
            raise ValueError("所选封面区域不足一个像素")
        crop = source.crop((left, top, right, bottom))
        output = io.BytesIO()
        crop.save(output, format="PNG")
    return image_data(output.getvalue())


def _same_import(existing: dict[str, Any], submitted: dict[str, Any], media: tuple[bytes, str, str] | None) -> bool:
    fields = ("name", "category", "package_color", "package_note", "description", "variant_label")
    if any(existing.get(field) != submitted.get(field) for field in fields):
        return False
    stored = existing.get("image_path")
    if media is None:
        return not stored
    digest = hashlib.sha256(media[0]).hexdigest()
    return isinstance(stored, str) and Path(stored).name.startswith(digest + ".")


def _commit_entries(cards_json: str, images: list[tuple[bytes, str, str]]) -> list[tuple[str, dict[str, Any], tuple[bytes, str, str] | None]]:
    try:
        cards = json.loads(cards_json)
    except json.JSONDecodeError as exc:
        raise ValueError("待导入服装卡格式无效") from exc
    parsed = parse_commit_cards(cards_json, len(images))
    if not isinstance(cards, list) or len(cards) != len(parsed):
        raise ValueError("待导入服装卡格式无效")
    return [(card_id, item, _selected_image(card, images)) for (card_id, item, _unused), card in zip(parsed, cards)]


def register_vision_tools(mcp, db, ensure_init, photos) -> None:
    """Register optional tools that send only explicitly supplied images to a configured service."""

    @mcp.tool()
    async def wardrobe_image_import_preview(images: list[str]) -> dict[str, Any]:
        """识别 1 到 8 张本次明确提供的图片，返回可编辑的服装卡草稿，不会写入衣柜。"""
        if not 1 <= len(images) <= MAX_IMAGES:
            raise ValueError(f"一次请选择 1 到 {MAX_IMAGES} 张图片")
        decoded = [_decode_image(encoded) for encoded in images]
        return await _image_drafts(decoded)

    @mcp.tool()
    async def wardrobe_image_import_commit(cards_json: str, images: list[str]) -> dict[str, Any]:
        """确认并导入图片识别草稿。cards_json 必须来自预览后经人工编辑确认的 drafts JSON 数组。"""
        if len(images) > MAX_IMAGES:
            raise ValueError(f"一次最多上传 {MAX_IMAGES} 张图片")
        decoded = [_decode_image(encoded) for encoded in images]
        entries = _commit_entries(cards_json, decoded)
        await ensure_init()
        existing = await db.imported_items([card_id for card_id, _item, _media in entries])
        by_id = {item["id"]: item for item in existing}
        if existing:
            if len(existing) != len(entries) or any(not _same_import(by_id[card_id], item, media) for card_id, item, media in entries):
                raise ValueError("这批服装卡已有不同内容，请刷新后确认，或使用新的草稿编号")
            return {"items": [by_id[card_id] for card_id, _item, _media in entries], "already_imported": True}
        created = []
        staged = []
        for card_id, item, media in entries:
            stored = dict(item)
            if media is not None:
                stored["image_path"] = await to_thread(photos.save, media, created)
            staged.append((card_id, stored))
        result, inserted = await db.add_imported_items(staged)
        if not inserted:
            final = {item["id"]: item for item in result}
            if any(not _same_import(final[card_id], item, media) for card_id, item, media in entries):
                raise ValueError("这批服装卡在导入期间已被写入不同内容，请刷新后确认")
        return {"items": result, "already_imported": not inserted}

    @mcp.tool()
    async def wardrobe_visual_review(
        item_ids: list[str],
        reviewer_name: str = "评审者",
        reviewer_persona: str = "",
        mode: str = "standard",
        occasion: str = "",
    ) -> dict[str, Any]:
        """点评本次明确选择且已有资料图的 1 到 8 件衣物。仅向安装者配置的视觉服务发送这些图片和本次填写的评审信息。"""
        ids = list(dict.fromkeys(item.strip() for item in item_ids if isinstance(item, str) and item.strip()))
        if not 1 <= len(ids) <= 8:
            raise ValueError("一次请选择 1 到 8 件不重复的衣物")
        await ensure_init()
        items = await db.get_items(ids)
        found = {item["id"] for item in items}
        missing = [item_id for item_id in ids if item_id not in found]
        if missing:
            raise ValueError(f"衣物不存在：{', '.join(missing)}")
        images = []
        context_items = []
        for item in items:
            image_path = item.get("image_path")
            if not image_path:
                raise ValueError(f"“{item.get('name') or item['id']}”缺少资料图")
            data, _extension, mime = await to_thread(photos.read, image_path)
            images.append((item.get("name") or item["id"], _data_url(data, mime)))
            context_items.append({
                "id": item["id"],
                "name": item.get("name"),
                "category": item.get("category"),
                "description": str(item.get("description") or "")[:2000],
            })
        key, url, model = _vision_settings()
        context = {
            "items": context_items,
            "weather": None,
            "preview_present": False,
            "source_summary": {"items": "selected_local_wardrobe_items"},
            "reviewer": {"name": reviewer_name[:80], "persona": reviewer_persona[:2000]},
            "intent": {"mode": mode, "occasion": occasion[:200]},
        }
        return await review_outfit(
            images=images,
            context=context,
            api_key=key,
            api_url=url,
            model=model,
        )
