"""Module B — Color Harmony (30 points).

Color pool = all primary + secondary + pattern extracted colors.
Hue dedup, achromatic excluded from hue count.
"""

from typing import Dict, List, Set

# 10 hues, ordered by color wheel adjacency
HUES = ["红", "橙", "黄", "绿", "蓝", "紫", "粉"]
ACHROMATIC = {"黑", "白"}
ALL_COLORS = set(HUES) | ACHROMATIC | {"棕"}

# Neighboring hue pairs (bidirectional)
NEIGHBORS = {
    "红": {"橙", "粉"},
    "橙": {"红", "黄"},
    "黄": {"橙", "绿"},
    "绿": {"黄", "蓝"},
    "蓝": {"绿", "紫"},
    "紫": {"蓝", "粉"},
    "粉": {"紫", "红"},
}


def _extract_color_pool(items: List[Dict]) -> Dict:
    """Extract color data from all items."""
    hues: Set[str] = set()
    all_colors: List[str] = []
    saturations: List[str] = []

    for it in items:
        for field in ("primary_color", "secondary_color"):
            c = it.get(field)
            if c and c in ALL_COLORS:
                all_colors.append(c)
                if c not in ACHROMATIC:
                    hues.add(c)
        for c in (it.get("pattern_colors") or []):
            if c and c in ALL_COLORS:
                all_colors.append(c)
                if c not in ACHROMATIC:
                    hues.add(c)
        s = it.get("saturation")
        if s:
            saturations.append(s)

    return {
        "hues": hues,
        "hue_count": len(hues),
        "all_colors": all_colors,
        "saturations": saturations,
    }


def _is_monochrome(hues: Set[str]) -> bool:
    """Check if all hues are the same (1 hue family)."""
    return len(hues) == 1


def _is_neighboring_pair(hues: Set[str]) -> bool:
    """Check if hues form 2 neighboring colors."""
    if len(hues) != 2:
        return False
    a, b = list(hues)
    return b in NEIGHBORS.get(a, set())


def _is_neighboring_group(hues: Set[str]) -> bool:
    """Check if all hues form a connected neighboring group."""
    if len(hues) <= 2:
        return _is_neighboring_pair(hues) if len(hues) == 2 else True
    # For 3+: check if the hues form a contiguous segment on the color wheel
    hues_list = list(hues)
    visited = {hues_list[0]}
    # BFS from first hue through neighbor relations
    queue = [hues_list[0]]
    while queue:
        h = queue.pop(0)
        for nb in NEIGHBORS.get(h, set()):
            if nb in hues and nb not in visited:
                visited.add(nb)
                queue.append(nb)
    return len(visited) == len(hues)


def score_color(items: List[Dict]) -> Dict:
    """Score color harmony.

    Returns:
        {"score": 0-30, "max": 30, "scheme": str, "details": [...]}
    """
    pool = _extract_color_pool(items)
    hues = pool["hues"]
    hue_count = pool["hue_count"]
    saturations = pool["saturations"]
    n_items = len(items)
    base = 15  # base score
    details = []

    # ── Single item outfit: skip, give neutral score ──
    clothing_items = [i for i in items if i["category"] not in ("鞋", "袜子", "头饰", "耳饰", "颈饰")]
    n_clothing = len(clothing_items)
    if n_clothing <= 1:
        return {
            "score": 21, "max": 30,
            "scheme": "单件搭配，色彩评分中立",
            "details": ["单件无色彩搭配，跳过评分"],
            "pool": pool,
        }

    # ── Hue-based bonus ──
    if hue_count == 0:
        # All achromatic (black/white only)
        is_all_solid = all(i.get("fabric_type") == "纯色" for i in clothing_items)
        if n_clothing >= 3 and is_all_solid:
            base -= 4
            details.append("全黑/白/灰且≥3件纯色无层次: -4")
        scheme = "全无彩色"
    elif hue_count == 1:
        base += 10
        scheme = f"同色系({'、'.join(hues)})"
        details.append(f"1色相({list(hues)[0]}): +10")
    elif hue_count == 2:
        if _is_neighboring_pair(hues):
            base += 8
            scheme = f"邻近双色({'、'.join(hues)})"
            details.append(f"2邻近主色({', '.join(hues)}): +8")
        else:
            base += 5
            scheme = f"双色({'、'.join(hues)})"
            details.append(f"2主色(非邻近): +5")
    elif hue_count <= 4:
        if _is_neighboring_group(hues):
            base += 4
            scheme = f"多色邻近({'、'.join(hues)})"
            details.append(f"{hue_count}色相近邻: +4")
        else:
            base += 2
            scheme = f"多色({'、'.join(hues)})"
            details.append(f"{hue_count}色相分散: +2")
    else:
        # hue_count > 4
        base -= 12
        scheme = f"色相溢出({'、'.join(hues)})"
        details.append(f">{4}色相: -12")

    # ── Saturation checks ──
    high_sat = sum(1 for s in saturations if s == "高")
    mid_sat = sum(1 for s in saturations if s == "中")
    low_sat = sum(1 for s in saturations if s == "低")

    if high_sat >= 2 and mid_sat == 0 and low_sat == 0:
        base -= 10
        details.append(f"饱和溢出({high_sat}件高饱和无缓冲): -10")

    # ── Clash detection (only for truly jarring color pairs) ──
    # Complementary/conflicting color pairs in Lolita context
    CLASH_PAIRS = {
        ("红", "绿"), ("红", "蓝"),
        ("橙", "蓝"), ("橙", "紫"),
        ("黄", "紫"),
        ("绿", "粉"), ("绿", "紫"),
        ("蓝", "粉"),
    }

    high_area = [i for i in items if i["category"] in ("JSK", "OP", "SK", "外套")]
    high_area_colors = [
        i.get("primary_color")
        for i in high_area
        if i.get("primary_color") and i["primary_color"] not in ACHROMATIC
    ]
    unique_hac = list(set(high_area_colors))
    if len(unique_hac) >= 2:
        clash_found = False
        for i, c1 in enumerate(unique_hac):
            for c2 in unique_hac[i + 1:]:
                pair = (c1, c2) if (c1, c2) in CLASH_PAIRS else ((c2, c1) if (c2, c1) in CLASH_PAIRS else None)
                if pair in CLASH_PAIRS:
                    clash_found = True
                    # Check if either is high saturation → worse
                    has_high = any(
                        it.get("saturation") == "高"
                        for it in high_area
                        if it.get("primary_color") in (c1, c2)
                    )
                    if has_high:
                        base -= 12
                        details.append(f"高饱和撞色({c1}vs{c2}): -12")
                    else:
                        base -= 8
                        details.append(f"撞色失调({c1}vs{c2}): -8")
        if not clash_found:
            details.append(f"高面积色相({', '.join(unique_hac)}): 无冲突")

    # ── Cap and floor ──
    score = max(1, min(30, base))

    return {
        "score": score,
        "max": 30,
        "scheme": scheme,
        "details": details,
        "pool": pool,
        "comment": _color_comment(score, scheme, details, pool, n_clothing),
    }


def _color_comment(score: int, scheme: str, details: list, pool: dict, n_clothing: int) -> str:
    parts = []

    if n_clothing <= 1:
        return "单件搭配跳过了色彩评分，给个中规中矩的基准分~"

    hue_count = pool.get("hue_count", 0)
    if hue_count == 0:
        parts.append("全身都是无彩色（黑/白），虽然安全但少了点色彩感。")
    elif hue_count == 1:
        parts.append(f"同色系搭配很高级，一个色相贯穿全身，视觉上统一又舒服。")
    elif hue_count == 2:
        parts.append(f"两种色相的组合{'是邻近色，过渡自然' if '邻近' in scheme else '不算邻近色，但搭配得当也能出彩'}。")
    elif hue_count <= 4:
        parts.append(f"{hue_count}种色相在搭配里算活泼了，洛丽塔通常控制在3色以内最佳。")
    else:
        parts.append(f"{hue_count}种色相太多了，配色有点散，像把颜料盘都穿身上了。")

    for d in details:
        if "饱和溢出" in d:
            parts.append("好几件高饱和单品堆在一起，视觉上没有缓冲色，看久了会累。")
        if "撞色" in d:
            parts.append("两个主色撞得有点猛，面积又差不多，谁都不让谁。")
        if "全黑/白/灰" in d:
            parts.append("全无彩色且≥3件都是纯色，层次感欠缺，容易像一块布。")

    if score >= 25:
        parts.append("色彩这块总体很舒服~")
    elif score >= 15:
        parts.append("色彩中规中矩，优化一下会更好。")
    else:
        parts.append("色彩方面需要大调整哦。")

    return " ".join(parts)
