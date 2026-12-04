"""Module C — Silhouette & Balance (25 points).

C1: Visual weight matching (12 points)
C2: Layering completeness (13 points)
"""

from typing import Dict, List


# Weight order: 高 > 中 > 低
WEIGHT_ORDER = {"高": 3, "中": 2, "低": 1}


def _upper_weight(items: List[Dict]) -> str | None:
    """Get the highest visual weight among upper-body items."""
    upper_cats = {"外搭", "内搭", "衬衫"}
    weights = [
        it["visual_weight"]
        for it in items
        if it["category"] in upper_cats and it.get("visual_weight")
    ]
    if not weights:
        return None
    return max(weights, key=lambda w: WEIGHT_ORDER.get(w, 0))


def _lower_weight(items: List[Dict]) -> str | None:
    """Get the visual weight of the lower-body main piece."""
    for cat in ("JSK", "SK", "OP"):
        for it in items:
            if it["category"] == cat and it.get("visual_weight"):
                return it["visual_weight"]
    return None


def score_weight(items: List[Dict]) -> Dict:
    """C1: Visual weight matching (12 points)."""
    upper = _upper_weight(items)
    lower = _lower_weight(items)

    if upper is None or lower is None:
        # Only one half present (e.g. OP only) — neutral
        return {"score": 8, "max": 12, "upper": upper, "lower": lower, "match": "单件无对比"}

    u_val = WEIGHT_ORDER.get(upper, 0)
    l_val = WEIGHT_ORDER.get(lower, 0)

    if u_val > l_val:
        # Upper heavier than lower = ideal (高+低 or 高+中 or 中+低)
        score = 12 if u_val - l_val >= 2 else 10
        match = "重心互补"
    elif u_val == l_val:
        if u_val == 3:  # 高+高
            score = 6
            match = "头重脚轻"
        elif u_val == 1:  # 低+低
            score = 8
            match = "重心沉坠"
        else:  # 中+中
            score = 9
            match = "重心一致偏中"
    else:
        # Lower heavier than upper (低重心上衣+高重心下装) — unusual
        score = 6
        match = "重心倒置"

    return {"score": score, "max": 12, "upper": upper, "lower": lower, "match": match}


def score_layering(items: List[Dict]) -> Dict:
    """C2: Layering completeness (13 points)."""
    cats = {it["category"] for it in items}
    has_op = "OP" in cats
    has_jsk = "JSK" in cats
    has_sk = "SK" in cats
    has_inner = "内搭" in cats
    has_shirt = "衬衫" in cats
    has_outer = "外搭" in cats
    has_coat = "外套" in cats
    has_main = has_op or has_jsk or has_sk

    n_layers = sum([has_inner or has_shirt, has_main, has_outer or has_coat])
    # outer and coat can coexist → if both present, count them separately
    if has_outer and has_coat and has_main:
        n_layers = 4 if (has_inner or has_shirt) else 3

    if has_op and not has_jsk and not has_sk:
        # OP-based: n_extra = pieces beyond OP itself
        n_extra = sum([has_inner, has_shirt, has_outer, has_coat])
        if n_extra >= 2:
            score = 13
            detail = f"OP+{n_extra}件(封顶13)"
        elif n_extra == 1:
            score = 11
            detail = "OP+外搭/外套(2件)"
        else:
            score = 7
            detail = "OP单件"
    elif has_jsk or has_sk:
        n_extra = sum([has_inner, has_shirt, has_outer, has_coat])
        if n_extra >= 2:
            score = 13
            detail = f"{n_extra+1}件套(封顶13)"
        elif n_extra == 1:
            score = 10
            detail = f"{'JSK' if has_jsk else 'SK'}+{'内搭' if has_inner else '衬衫' if has_shirt else '外搭' if has_outer else '外套'}(2件套)"
        else:
            score = 5
            detail = f"{'JSK' if has_jsk else 'SK'}单穿(无内搭)"
    else:
        score = 0
        detail = "无主体裙装"

    return {"score": score, "max": 13, "layers": n_extra + (1 if has_main else 0), "detail": detail}


def score_silhouette(items: List[Dict]) -> Dict:
    """Run full Module C scoring."""
    c1 = score_weight(items)
    c2 = score_layering(items)
    total = c1["score"] + c2["score"]
    return {
        "score": total,
        "max": 25,
        "c1": c1,
        "c2": c2,
        "comment": _silhouette_comment(c1, c2, total),
    }


def _silhouette_comment(c1: dict, c2: dict, total: int) -> str:
    parts = []

    match = c1.get("match", "")
    upper = c1.get("upper", "")
    lower = c1.get("lower", "")
    if "重心互补" in match:
        parts.append(f"上半身{'重心偏高' if upper == '高' else ''}下半身{'重心偏低' if lower == '低' else ''}，重心互补看着很平衡。")
    elif "头重脚轻" in match:
        parts.append("上半身和下半身重心都偏高，有点头重脚轻，视觉上不太稳。")
    elif "重心沉坠" in match:
        parts.append("上下重心都偏低，整体有点往下坠，缺一点提气的元素。")
    elif "倒置" in match:
        parts.append("上半身比下半身还轻，重心倒过来了不太对劲。")
    elif "一致" in match:
        parts.append("上下重心一致偏中，四平八稳不功不过。")
    else:
        parts.append("只有一个主体单品，重心没有对比对象。")

    detail = c2.get("detail", "")
    parts.append(f"层次方面是{detail}。")

    if total >= 22:
        parts.append("版型和层次感很棒~")
    elif total >= 15:
        parts.append("版型大体OK，微调一下会更好。")
    else:
        parts.append("版型这边扣分比较多，需要调整。")

    return " ".join(parts)
