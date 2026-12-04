"""Provider-neutral contract for batch image wardrobe imports."""

from __future__ import annotations

import json
import math
import re

from .wardrobe_db import CLOTHING_CATEGORIES, COLORS_10

MAX_IMAGES = 8
MAX_CARDS = 32
CARD_ID = re.compile(r"^[a-f0-9]{32}$")


def _text(value, limit):
    return value.strip()[:limit] if isinstance(value, str) else ""


def _box(value):
    if not isinstance(value, list) or len(value) != 4:
        return None
    try:
        result = [round(float(part), 4) for part in value]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(part) for part in result) or any(part < 0 or part > 1 for part in result):
        return None
    return result if result[0] < result[2] and result[1] < result[3] else None


def normalize_preview(raw, image_count):
    try:
        source = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("图片识别没有返回可编辑草稿，请重试") from exc
    drafts = source.get("drafts") if isinstance(source, dict) else None
    if not isinstance(drafts, list):
        raise ValueError("图片识别没有返回服装卡草稿，请重试")
    if len(drafts) > MAX_CARDS:
        raise ValueError(f"本批识别出超过 {MAX_CARDS} 张服装卡，请拆分图片后重试")
    result, seen = [], set()
    for source_draft in drafts:
        if not isinstance(source_draft, dict):
            continue
        category = _text(source_draft.get("category"), 20)
        category = category if category in CLOTHING_CATEGORIES else ""
        review_note = _text(source_draft.get("review_note"), 200)
        if category in {"OP", "JSK"}:
            printed = _text(source_draft.get("category_text"), 100).upper()
            terms = ("OP", "一件式") if category == "OP" else ("JSK", "吊带裙", "背心裙")
            confirmed = any(re.search(r"(?<![A-Z])" + term + r"(?![A-Z])", printed) for term in terms)
            if not confirmed and source_draft.get("material_view") != "isolated":
                category = ""
                review_note = "请确认主裙是 OP 还是 JSK。"
        name = _text(source_draft.get("name"), 140)
        if not category and re.fullmatch(r"(?:XXS|XS|S|M|L|XL|XXL|\d{2,3})", name, re.I):
            continue
        index = source_draft.get("photo_index")
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < image_count:
            index = None
        kind = _text(source_draft.get("photo_kind"), 12)
        kind = kind if kind in {"original", "screenshot", "none"} else ("none" if index is None else "original")
        box = None if kind != "screenshot" else _box(source_draft.get("photo_box"))
        if index is None or kind == "none" or (kind == "screenshot" and box is None):
            kind, index = "none", None
        if kind == "original":
            box = [0, 0, 1, 1]
        indexes = source_draft.get("source_indices")
        indexes = indexes if isinstance(indexes, list) else []
        indexes = list(dict.fromkeys(i for i in indexes if not isinstance(i, bool) and isinstance(i, int) and 0 <= i < image_count))
        if index is not None and index not in indexes:
            indexes.insert(0, index)
        color = _text(source_draft.get("package_color"), 20)
        result_draft = {
            "name": name, "category": category,
            "variant_label": _text(source_draft.get("variant_label"), 100),
            "package_color": color if color in COLORS_10 else "",
            "package_note": _text(source_draft.get("package_note"), 160),
            "description": _text(source_draft.get("description"), 800),
            "photo_index": index, "photo_kind": kind, "photo_box": box,
            "source_indices": indexes, "review_note": review_note,
        }
        key = (name, category, result_draft["variant_label"], index, kind, tuple(box or ()))
        if key not in seen:
            result.append(result_draft)
            seen.add(key)
    notices = source.get("notices", []) if isinstance(source, dict) else []
    return {"drafts": result, "notices": [_text(note, 200) for note in notices[:8] if _text(note, 200)]}


def vision_prompt(image_count):
    return f'''整理这 {image_count} 张图里的目标商品，输出待核对服装卡。每个明确商品或款色一张，同款的照片与资料截图合在一张卡。商品页尺码选项、拍摄道具、模特其余穿搭仅作画面背景。纯价格、参数或孤立配图可没有草稿。
图号从 0 开始。source_indices 列全部来源。封面首选该商品的独立原图，photo_kind 为 original，photo_box 为 [0,0,1,1]。仅有截图时，photo_kind 为 screenshot，photo_box 圈界面内整块商品照片，保留完整裙摆。没有合适照片时用 none，photo_index 和 photo_box 为 null。
name 只填明确的款名；标题混有店名和营销词时留取款名。package_note 只填能帮助搭配的裙长、款式位置或穿法。description 仅写可见服装特征。material_view 描述主图的展示方式，真人穿着或有人物造型为 worn，单件平铺、挂拍或单件人台为 isolated，其余为 unknown。category_text 逐字抄商品页明写的裙型术语，缺失留空。真人叠穿且无明示裙型时 category 留空。review_note 只指出本卡需核对的字段，确定时留空。notices 仅用于没有生成草稿的图。
只输出 JSON，示例结构：{{"drafts":[{{"name":"","category":"","category_text":"","material_view":"worn","variant_label":"","package_color":"","package_note":"","description":"","photo_index":0,"photo_kind":"original","photo_box":[0,0,1,1],"source_indices":[0],"review_note":""}}],"notices":[]}}。category 取 {", ".join(CLOTHING_CATEGORIES)} 之一或空，package_color 取 {", ".join(COLORS_10)} 之一或空。'''


def parse_commit_cards(value, image_count):
    try:
        cards = json.loads(value)
    except json.JSONDecodeError as exc:
        raise ValueError("待导入服装卡格式无效") from exc
    if not isinstance(cards, list) or not 1 <= len(cards) <= MAX_CARDS:
        raise ValueError(f"请选择 1 到 {MAX_CARDS} 张待导入服装卡")
    if not 0 <= image_count <= MAX_CARDS:
        raise ValueError(f"一次最多上传 {MAX_CARDS} 张封面图")
    result, ids = [], set()
    for card in cards:
        if not isinstance(card, dict):
            raise ValueError("待导入服装卡格式无效")
        card_id = card.get("id")
        if not isinstance(card_id, str) or not CARD_ID.fullmatch(card_id) or card_id in ids:
            raise ValueError("每张待导入服装卡需要唯一的 32 位标识")
        ids.add(card_id)
        index = card.get("photo_index")
        if index is not None and (isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < image_count):
            raise ValueError("服装卡引用的封面图不存在")
        result.append((card_id, {
            "name": _text(card.get("name"), 140) or None,
            "category": _text(card.get("category"), 20),
            "package_color": _text(card.get("package_color"), 20) or None,
            "package_note": _text(card.get("package_note"), 160) or None,
            "description": _text(card.get("description"), 800) or None,
            "variant_label": _text(card.get("variant_label"), 100) or None,
        }, index))
    return result
