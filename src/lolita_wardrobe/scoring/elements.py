"""Module D — Style & Element Coherence (10 points)."""

from typing import Dict, List, Set


# Style tags that conflict when combined across pieces
STYLE_CONFLICTS = {
    ("哥特", "甜美"): "暗黑vs甜美的风格撕裂",
    ("哥特", "elo"): "哥特与elo轻微不兼容",
    ("华丽", "elo"): None,  # compatible
}

# Atmosphere conflicts
ATMOSPHERE_CONFLICTS = {
    ("甜系", "暗黑"): "甜系vs暗黑氛围对立",
    ("清新", "华丽"): "清新vs华丽氛围对立",
    ("甜系", "复古"): None,
    ("暗黑", "华丽"): None,
    ("清新", "暗黑"): "清新vs暗黑氛围对立",
    ("甜系", "华丽"): None,
    ("复古", "暗黑"): None,
    ("学院", "华丽"): "学院vs华丽轻微不兼容",
}


def score_elements(items: List[Dict]) -> Dict:
    """Score style coherence and element matching.

    Returns:
        {"score": -5 to +5, "max": 10, "details": [...]}
    """
    details = []
    score = 0

    # ── Style tag coherence ──
    all_styles: Set[str] = set()
    for it in items:
        for t in (it.get("style_tags") or []):
            if t:
                all_styles.add(t)

    if len(all_styles) >= 3:
        score -= 5
        details.append(f"风格标签跨≥3类({', '.join(all_styles)}): -5")
    elif len(all_styles) == 2:
        a, b = list(all_styles)
        conflict = STYLE_CONFLICTS.get((a, b)) or STYLE_CONFLICTS.get((b, a))
        if conflict:
            score -= 5
            details.append(f"风格冲突({a}vs{b}): {conflict}, -5")
        else:
            details.append(f"风格标签2类({a}+{b}): 兼容")
    elif len(all_styles) == 1:
        score += 3
        details.append(f"风格统一({list(all_styles)[0]}): +3")
    # 0 styles (accessories) → 0

    # ── Atmosphere conflicts ──
    atmospheres = [
        it["pattern_atmosphere"]
        for it in items
        if it.get("pattern_atmosphere")
    ]
    unique_atm = list(set(atmospheres))
    if len(unique_atm) >= 2:
        has_conflict = False
        for i, a in enumerate(unique_atm):
            for b in unique_atm[i + 1:]:
                conflict_msg = ATMOSPHERE_CONFLICTS.get((a, b)) or ATMOSPHERE_CONFLICTS.get((b, a))
                if conflict_msg:
                    score -= 3
                    details.append(f"氛围冲突({a}vs{b}): {conflict_msg}, -3")
                    has_conflict = True
        if not has_conflict:
            details.append(f"氛围标签{len(unique_atm)}类: 无冲突")
    elif len(unique_atm) == 1:
        score += 1
        details.append(f"氛围统一({unique_atm[0]}): +1")

    # ── Set bonus ──
    set_names = [
        it["set_name"]
        for it in items
        if it.get("set_name")
    ]
    if len(set_names) >= 2:
        from collections import Counter
        set_counts = Counter(set_names)
        if max(set_counts.values()) >= 2:
            matched = [s for s, c in set_counts.items() if c >= 2]
            score += 5
            details.append(f"套装匹配({', '.join(matched)}): +5")

    # ── Element echo ──
    elements = [
        it["pattern_element"]
        for it in items
        if it.get("pattern_element")
    ]
    if len(elements) >= 2:
        # Check for identical elements
        from collections import Counter
        counts = Counter(elements)
        if max(counts.values()) >= 2:
            echoed = [e for e, c in counts.items() if c >= 2]
            score += 5
            details.append(f"元素完美呼应({'、'.join(echoed)}): +5")
        elif len(set(elements)) < len(elements) / 2:
            score += 3
            details.append("元素部分呼应: +3")
        else:
            details.append("元素无交集")

    # Cap
    score = max(-5, min(5, score))
    # Map -5..5 to 0..10
    final = score + 5

    return {
        "score": final,
        "max": 10,
        "raw": score - 5,
        "details": details,
        "comment": _elements_comment(final, details),
    }


def _elements_comment(score: int, details: list) -> str:
    parts = []
    for d in details:
        if "风格统一" in d:
            parts.append("风格标签完全一致，搭配的方向感很明确~")
        elif "风格冲突" in d:
            parts.append("不同单品的风格标签互相矛盾，风格撕裂感比较强。")
        elif "风格标签跨≥3类" in d:
            parts.append("风格标签太分散了，什么都想要反而抓不住重点。")
        elif "氛围冲突" in d:
            parts.append("单品的柄图氛围互相冲突，一个往甜系走一个往暗黑走，不太搭。")
        elif "氛围统一" in d:
            parts.append("柄图氛围一致，主题感加分。")
        elif "元素完美呼应" in d:
            parts.append("有相同的柄图元素跨单品呼应，细节感很棒！")
        elif "套装匹配" in d:
            parts.append("同系列套装搭配，天生的默契感~")
        elif "风格" in d and "兼容" in d:
            parts.append("风格虽然不是完全相同，但可以兼容共存。")

    if score >= 8:
        parts.append("风格元素这块蛮好的~")
    elif score >= 5:
        parts.append("风格元素中规中矩。")
    else:
        parts.append("风格这边冲突比较多，需要统一一下方向。")

    return " ".join(parts) if parts else "风格元素无特别加分或扣分。"
