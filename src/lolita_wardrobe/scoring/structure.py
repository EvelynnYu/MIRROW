"""Module A — Structure & Comfort Check (35 points).

A1: Basic structure correctness (20 points)
A2: Temperature comfort (15 points)
"""

from typing import Dict, List, Tuple


# ── A1: Structure Rules ─────────────────────────────────────────

# Sleeve style conflict: 大姬袖 + 外套
LARGE_PRINCESS_COAT_PENALTY = 8
# Sleeve style conflict: 小姬袖 + 窄袖外套
SMALL_PRINCESS_NARROW_COAT_PENALTY = 6
# Short-sleeve coat + long-sleeve OP
SHORT_COAT_LONG_OP_PENALTY = 8
# Long-sleeve OP + layering inner (non-false-collar)
LONG_OP_LAYER_PENALTY = 5
# Short-sleeve OP + short-sleeve inner
SHORT_OP_SHORT_INNER_PENALTY = 3


def check_structure(items: List[Dict]) -> Dict:
    """Check structural validity of an outfit.

    Returns:
        {
            "valid": bool,
            "fatal": bool,
            "score": int,       # 0-20
            "penalties": [str],
            "warnings": [str],
        }
    """
    penalties = []
    warnings = []

    cats = {it["category"] for it in items}
    has_js = "JSK" in cats or "SK" in cats
    has_op = "OP" in cats
    has_sk = "SK" in cats
    has_inner = "内搭" in cats
    has_shirt = "衬衫" in cats
    has_outer = "外搭" in cats
    has_coat = "外套" in cats
    has_dress = has_js or has_op  # has a main dress piece
    has_top = has_shirt or has_op or has_js  # something covers upper body

    # ── Fatal errors ──

    # 内搭 + SK (even with coat)
    inner_items = [it for it in items if it["category"] == "内搭" and it.get("is_transparent_or_crop")]
    if inner_items and has_sk:
        return {
            "valid": False, "fatal": True, "score": 0,
            "penalties": ["内搭(透明/短款) + SK: 结构错误，无论有无外套"],
            "warnings": [],
        }

    # 内搭 alone (no JSK/SK/OP to cover upper body)
    if inner_items and not (has_js or has_op):
        return {
            "valid": False, "fatal": True, "score": 0,
            "penalties": ["内搭(透明/短款)单穿: 无JSK/OP覆盖上半身，结构错误"],
            "warnings": [],
        }

    # Missing both top and dress
    if not has_dress and not has_top:
        return {
            "valid": False, "fatal": True, "score": 0,
            "penalties": ["缺少主体裙装(JSK/OP/SK)，无法评分"],
            "warnings": [],
        }

    # Missing dress (only top, no bottom)
    if not has_dress:
        return {
            "valid": False, "fatal": True, "score": 0,
            "penalties": ["缺少下装(SK/JSK/OP)，无法评分"],
            "warnings": [],
        }

    # Duplicate main pieces
    jsk_count = sum(1 for it in items if it["category"] == "JSK")
    op_count = sum(1 for it in items if it["category"] == "OP")
    sk_count = sum(1 for it in items if it["category"] == "SK")
    if jsk_count > 1 or op_count > 1 or sk_count > 1 or (jsk_count + op_count + sk_count > 2):
        return {
            "valid": False, "fatal": True, "score": 0,
            "penalties": ["重复主体裙装(存在多个JSK/OP/SK)"],
            "warnings": [],
        }

    # ── Non-fatal structural penalties ──

    score = 20

    # Short-sleeve coat + long-sleeve OP
    if has_coat and has_op:
        coat = next((it for it in items if it["category"] == "外套"), None)
        op = next((it for it in items if it["category"] == "OP"), None)
        if coat and op and coat.get("sleeve_length") == "短袖" and op.get("sleeve_length") == "长袖":
            score -= SHORT_COAT_LONG_OP_PENALTY
            penalties.append(f"短袖外套+长袖OP: -{SHORT_COAT_LONG_OP_PENALTY}")

    # 大姬袖 + 外套
    if has_coat:
        princess_items = [
            it for it in items
            if it["category"] in ("内搭", "OP") and it.get("sleeve_style") == "大姬袖"
        ]
        if princess_items:
            score -= LARGE_PRINCESS_COAT_PENALTY
            penalties.append(f"大姬袖({princess_items[0]['category']})+外套: -{LARGE_PRINCESS_COAT_PENALTY}")

    # 小姬袖 + 窄袖外套
    if has_coat:
        small_princess = [
            it for it in items
            if it["category"] in ("内搭", "OP") and it.get("sleeve_style") == "小姬袖"
        ]
        coat_narrow = next((it for it in items if it["category"] == "外套" and it.get("sleeve_style") == "窄袖"), None)
        if small_princess and coat_narrow:
            score -= SMALL_PRINCESS_NARROW_COAT_PENALTY
            penalties.append(f"小姬袖+窄袖外套: -{SMALL_PRINCESS_NARROW_COAT_PENALTY}")

    # Long-sleeve OP + inner/shirt layering
    if has_op and (has_inner or has_shirt):
        op = next((it for it in items if it["category"] == "OP"), None)
        if op and op.get("sleeve_length") == "长袖":
            score -= LONG_OP_LAYER_PENALTY
            penalties.append(f"长袖OP+叠穿内搭/衬衫: -{LONG_OP_LAYER_PENALTY}")

    # Short-sleeve OP + short-sleeve inner
    if has_op and has_inner:
        op = next((it for it in items if it["category"] == "OP"), None)
        inner_short = next((it for it in items if it["category"] == "内搭" and it.get("sleeve_length") == "短袖"), None)
        if op and op.get("sleeve_length") == "短袖" and inner_short:
            score -= SHORT_OP_SHORT_INNER_PENALTY
            penalties.append(f"短袖OP+短袖内搭: -{SHORT_OP_SHORT_INNER_PENALTY}")

    # 泡泡袖 + 外搭 (puff sleeve too voluminous for cardigan)
    PUFFY_SLEEVE_OUTER_PENALTY = 5
    if has_outer:
        puffy_items = [
            it for it in items
            if it.get("sleeve_style") == "泡泡袖"
        ]
        if puffy_items:
            score -= PUFFY_SLEEVE_OUTER_PENALTY
            penalties.append(f"泡泡袖({puffy_items[0]['category']})+外搭(穿着不适): -{PUFFY_SLEEVE_OUTER_PENALTY}")

    # Warnings (non-scoring)
    # JSK only (no inner, no shirt)
    if jsk_count == 1 and not has_inner and not has_shirt and not has_op:
        warnings.append("JSK无内搭: 请确认胸前设计是否允许单穿")

    return {
        "valid": True,
        "fatal": False,
        "score": max(0, score),
        "penalties": penalties,
        "warnings": warnings,
    }


# ── A2: Comfort ─────────────────────────────────────────────────


def check_comfort(items: List[Dict], day_temp: float, min_temp: float) -> Dict:
    """Check temperature comfort of an outfit.

    Args:
        items: list of wardrobe items
        day_temp: daytime average temperature in °C
        min_temp: minimum temperature in °C

    Returns:
        {"score": 0-15, "sum": int, "ideal_range": str, "note": str}
    """
    temp_sum = sum(it.get("temperature_score") or 0 for it in items)

    # Determine ideal SUM range based on day temperature
    if day_temp > 30:
        ideal = (2, 5)
        ideal_str = "2-5"
    elif day_temp > 20:
        ideal = (4, 8)
        ideal_str = "4-8"
    elif day_temp > 10:
        ideal = (7, 12)
        ideal_str = "7-12"
    else:
        ideal = (10, 22)
        ideal_str = "10-22"

    lo, hi = ideal
    if lo <= temp_sum <= hi:
        score = 15
        note = "衣物厚度与气温匹配"
    elif temp_sum < lo:
        # Too thin — dangerous in cold weather, uncomfortable in hot
        gap = lo - temp_sum
        if gap <= 2:
            score = 10
            note = "衣物略偏薄，尚可接受"
        elif gap <= 4:
            score = 5
            note = "衣物偏薄，体感偏冷"
        else:
            score = 2
            note = "衣物严重不足，体感很冷"
    else:
        # Too thick — less serious than too thin (you can remove layers)
        gap = temp_sum - hi
        if gap <= 2:
            score = 12
            note = "衣物略偏厚，轻微闷热"
        elif gap <= 5:
            score = 8
            note = "衣物偏厚，可能闷热"
        else:
            score = 5
            note = "衣物过厚，明显闷热"

    # Extra penalty: min_temp < 10°C and no thick coat
    if min_temp < 10:
        has_thick_coat = any(
            it["category"] == "外套" and (it.get("temperature_score") or 0) >= 6
            for it in items
        )
        if not has_thick_coat:
            score = max(0, score - 2)
            note += "；低温无厚外套额外-2"

    return {
        "score": score,
        "sum": temp_sum,
        "ideal_range": ideal_str,
        "day_temp": day_temp,
        "note": note,
    }


def score_structure(items: List[Dict], day_temp: float = 20, min_temp: float = 10) -> Dict:
    """Run full Module A scoring.

    Returns:
        {"score": 0-35, "a1": {...}, "a2": {...}}
    """
    a1 = check_structure(items)
    if a1["fatal"]:
        return {"score": 0, "max": 35, "a1": a1, "a2": None}

    a2 = check_comfort(items, day_temp, min_temp)
    total = a1["score"] + a2["score"]
    return {
        "score": total,
        "max": 35,
        "a1": a1,
        "a2": a2,
        "comment": _struct_comment(total, a1, a2),
    }


def _struct_comment(total: int, a1: dict, a2: dict | None) -> str:
    """Generate natural-language comment for structure module."""
    parts = []

    if a2:
        parts.append(a2.get("note", ""))
        if a2.get("note", "").startswith("衣物"):
            parts[0] = f"舒适度方面，{parts[0]}。"

    if a1.get("penalties"):
        for p in a1["penalties"]:
            if "内搭" in p and "SK" in p:
                parts.append("内搭配半裙是结构硬伤，上半身没有连衣裙覆盖，这么穿出门会走光的。")
            elif "内搭" in p and "单穿" in p:
                parts.append("透明或过短的内搭不能单独穿，需要JSK或OP来遮住上半身。")
            elif "短袖外套" in p and "长袖OP" in p:
                parts.append("短袖外套配长袖OP，袖口会堆在一起不太利落。")
            elif "大姬袖" in p:
                parts.append("大姬袖的袖子太蓬了，塞进外套会不舒服。")
            elif "小姬袖" in p and "窄袖" in p:
                parts.append("小姬袖的蓬度和窄袖外套的紧窄不太搭，袖型会打架。")
            elif "长袖OP" in p and "叠穿" in p:
                parts.append("长袖OP里面再叠内搭，袖管会鼓鼓囊囊的。")
            elif "短袖OP" in p and "短袖内搭" in p:
                parts.append("短袖OP配短袖内搭，两个短袖叠一起层次感不太对。")
            elif "泡泡袖" in p:
                parts.append("泡泡袖太蓬了，穿外搭会卡袖子超不舒服的。")
            else:
                parts.append(p)

    if a1.get("warnings"):
        for w in a1["warnings"]:
            if "JSK无内搭" in w:
                parts.append("JSK没穿内搭，如果胸前设计够高就OK，否则建议加件衬衫。")

    if a1.get("score", 0) == 20 and not a1.get("penalties"):
        parts.insert(0, "结构上没有扣分项，搭配框架是合理的。")

    if total == 35:
        return "结构完美，厚度也刚好匹配气温，穿出去体感会很舒服~ " + " ".join(parts[1:]) if len(parts) > 1 else "结构完美，厚度也刚好匹配气温，穿出去体感会很舒服~"

    return " ".join(parts) if parts else "结构无异常。"
