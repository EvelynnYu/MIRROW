"""Colour, theme, balance and completion rules for Lolita scoring v2."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .style_ontology import profile_from_item
from .v2_contracts import AxisResult, EvaluationIntent, criterion
from .v2_structure import (
    COVER_CATEGORIES,
    DECOR,
    HEAD_CATEGORIES,
    INNER_CATEGORIES,
    LEG_CATEGORIES,
    MAIN_CATEGORIES,
    OVERLAY_CATEGORIES,
    SHOE_CATEGORIES,
    TOP_CATEGORIES,
    VOLUME,
    category_of,
    find_petticoat,
    main_items,
)


def _palette(item: Mapping[str, Any]) -> set[str]:
    colors = set(item.get("palette_colors") or [])
    for field in ("primary_color", "secondary_color"):
        if item.get(field):
            colors.add(str(item[field]))
    colors.update(str(color) for color in (item.get("pattern_colors") or []) if color)
    return colors


def _zone(item: Mapping[str, Any]) -> str | None:
    explicit = item.get("visual_zone")
    if explicit:
        return str(explicit)
    category = category_of(item)
    if category in OVERLAY_CATEGORIES:
        return "main" if category in {"围裙", "罩裙"} else "upper"
    if category in HEAD_CATEGORIES or category == "耳饰":
        return "head"
    if category in TOP_CATEGORIES | INNER_CATEGORIES | COVER_CATEGORIES | {"颈饰"}:
        return "upper"
    if category in MAIN_CATEGORIES:
        return "main"
    if category in LEG_CATEGORIES:
        return "legs"
    if category in SHOE_CATEGORIES:
        return "feet"
    if category in {"包", "手饰"}:
        return "accessory"
    return None


def color_axis(items: Sequence[Mapping[str, Any]], mode: str) -> AxisResult:
    main = main_items(items)[0]
    main_palette = _palette(main)
    visible_items = [item for item in items if _zone(item)]
    support = [item for item in visible_items if item is not main]
    criteria = []

    if main_palette and support:
        supported = sum(bool(_palette(item) & main_palette) for item in support if _palette(item))
        comparable = sum(bool(_palette(item)) for item in support)
        if comparable:
            ratio = supported / comparable
            criteria.append(criterion(
                "palette_anchor", "主体配色锚点", 8, round(2 + 6 * ratio, 2),
                f"{supported}/{comparable} 件辅助单品呼应主体配色",
            ))
        else:
            criteria.append(criterion("palette_anchor", "主体配色锚点", 8, None, "辅助单品缺少颜色信息"))
    else:
        criteria.append(criterion("palette_anchor", "主体配色锚点", 8, None, "缺少主体或辅助单品配色证据"))

    color_zones: dict[str, set[str]] = {}
    for item in visible_items:
        zone = _zone(item)
        for color in _palette(item):
            color_zones.setdefault(color, set()).add(str(zone))
    echoed = [color for color, zones in color_zones.items() if len(zones) >= 2]
    if color_zones:
        target = 1 if mode == "light" else 2
        awarded = 8 if len(echoed) >= target else 5 if echoed else 2
        criteria.append(criterion(
            "zone_echo", "跨区域颜色呼应", 8, awarded,
            f"跨区域呼应色：{', '.join(sorted(echoed)) or '无'}",
        ))
    else:
        criteria.append(criterion("zone_echo", "跨区域颜色呼应", 8, None, "缺少可见区域颜色"))

    major_categories = MAIN_CATEGORIES | TOP_CATEGORIES | COVER_CATEGORIES
    unsupported = []
    for item in items:
        color = item.get("primary_color")
        if item is main or category_of(item) not in major_categories or not color:
            continue
        if color not in main_palette and len(color_zones.get(str(color), set())) < 2:
            unsupported.append(str(color))
    criteria.append(criterion(
        "area_competition", "大面积颜色竞争", 5,
        5 if not unsupported else max(0, 5 - 2 * len(unsupported)),
        "没有孤立的大面积新颜色" if not unsupported else f"未被支持的大面积颜色：{', '.join(unsupported)}",
    ))

    saturations = [item.get("saturation") for item in visible_items if item.get("saturation")]
    if saturations:
        high = sum(value in {"高", "high"} for value in saturations)
        low = sum(value in {"低", "low"} for value in saturations)
        awarded = 2 if high >= 2 and low == 0 else 4
        criteria.append(criterion(
            "saturation", "饱和度组织", 4, awarded,
            "多处高饱和且缺少视觉缓冲" if awarded < 4 else "饱和度层次存在缓冲",
        ))
    else:
        criteria.append(criterion("saturation", "饱和度组织", 4, None, "缺少饱和度证据"))

    return AxisResult("color", "色彩组织", 25, criteria)


def theme_axis(items: Sequence[Mapping[str, Any]]) -> AxisResult:
    main = main_items(items)[0]
    main_profile = profile_from_item(main)
    support = [item for item in items if item is not main and _zone(item)]
    criteria = []

    support_profiles = [profile_from_item(item) for item in support]
    comparable = [profile for profile in support_profiles if profile.families]
    if main_profile.families and comparable:
        coherent = sum(
            bool(set(main_profile.families) & set(profile.families) or main_profile.themes & profile.themes)
            for profile in comparable
        )
        ratio = coherent / len(comparable)
        criteria.append(criterion(
            "family_bridge", "风格家族与桥接", 8, round(2 + 6 * ratio, 2),
            f"{coherent}/{len(comparable)} 件辅助单品与主体存在家族或主题桥接",
        ))
    else:
        criteria.append(criterion("family_bridge", "风格家族与桥接", 8, None, "风格家族证据不足"))

    main_motifs = set(main.get("motifs") or []) | set(main_profile.themes)
    support_motifs = [
        set(item.get("motifs") or []) | profile_from_item(item).themes for item in support
    ]
    comparable_motifs = [motifs for motifs in support_motifs if motifs]
    if main_motifs and comparable_motifs:
        echoed = sum(bool(main_motifs & motifs) for motifs in comparable_motifs)
        criteria.append(criterion(
            "motif", "主题与纹样叙事", 6, round(2 + 4 * echoed / len(comparable_motifs), 2),
            f"{echoed}/{len(comparable_motifs)} 件辅助单品呼应主体主题",
        ))
    else:
        criteria.append(criterion("motif", "主题与纹样叙事", 6, None, "主题或 motif 证据不足"))

    densities = [
        DECOR.get(str(item.get("decor_density")))
        for item in items if _zone(item) and item.get("decor_density") is not None
    ]
    if len(densities) >= 2 and all(value is not None for value in densities):
        spread = max(densities) - min(densities)
        criteria.append(criterion(
            "decor_density", "装饰密度", 4,
            4 if spread <= 1 else 2 if spread == 2 else 0,
            f"装饰密度跨度 {spread} 级",
        ))
    else:
        criteria.append(criterion("decor_density", "装饰密度", 4, None, "装饰密度证据不足"))

    known_materials = [
        set(item.get("material_language") or [])
        for item in items if _zone(item) and item.get("material_language")
    ]
    if len(known_materials) >= 2:
        shared = set.intersection(*known_materials)
        criteria.append(criterion(
            "material", "材质语言", 2, 2 if shared else 1,
            "材质语言有直接呼应" if shared else "材质不同，但未判定为冲突",
        ))
    else:
        criteria.append(criterion("material", "材质语言", 2, None, "材质语言证据不足"))

    return AxisResult("theme", "主题与装饰语言", 20, criteria)


def balance_axis(items: Sequence[Mapping[str, Any]], mode: str) -> AxisResult:
    main = main_items(items)[0]
    has_head = any(category_of(item) in HEAD_CATEGORIES for item in items)
    has_legs = any(category_of(item) in LEG_CATEGORIES for item in items)
    has_shoes = any(category_of(item) in SHOE_CATEGORIES for item in items)
    criteria = []

    if has_head:
        head = next(item for item in items if category_of(item) in HEAD_CATEGORIES)
        head_volume = VOLUME.get(str(head.get("visual_volume")))
        skirt_volume = VOLUME.get(str(main.get("skirt_capacity")))
        if head_volume is not None and skirt_volume is not None:
            gap = abs(head_volume - skirt_volume)
            criteria.append(criterion(
                "head_balance", "头部与裙摆体量", 5,
                5 if gap <= 1 else 3 if gap == 2 else 1,
                f"头饰与裙摆体量差 {gap} 级",
            ))
        else:
            criteria.append(criterion("head_balance", "头部与裙摆体量", 5, None, "缺少头饰或裙摆体量证据"))
    elif mode == "light":
        criteria.append(criterion("head_balance", "头部与裙摆体量", 5, 4, "轻 Lo 模式允许有意识地省略头饰"))
    else:
        criteria.append(criterion("head_balance", "头部与裙摆体量", 5, 1, "标准完整搭配缺少头部收束"))

    if has_shoes and (has_legs or mode == "light"):
        criteria.append(criterion("leg_foot", "腿部与鞋履", 4, 4, "腿脚区域符合当前强度模式"))
    elif has_shoes:
        criteria.append(criterion("leg_foot", "腿部与鞋履", 4, 2, "有鞋履但未提供腿部单品"))
    else:
        criteria.append(criterion("leg_foot", "腿部与鞋履", 4, 0, "缺少鞋履"))

    upper_density = [
        DECOR.get(str(item.get("decor_density")))
        for item in items if _zone(item) in {"head", "upper"} and item.get("decor_density")
    ]
    lower_density = DECOR.get(str(main.get("decor_density")))
    known_upper = [value for value in upper_density if value is not None]
    if known_upper and lower_density is not None:
        gap = abs(max(known_upper) - lower_density)
        criteria.append(criterion(
            "detail_balance", "上下装饰密度", 3, 3 if gap <= 1 else 1,
            f"上下装饰密度差 {gap} 级",
        ))
    else:
        criteria.append(criterion("detail_balance", "上下装饰密度", 3, None, "上下装饰密度证据不足"))

    zones = {_zone(item) for item in items if _zone(item)}
    spread = len(zones & {"head", "upper", "main", "legs", "feet"})
    target = 3 if mode == "light" else 4
    criteria.append(criterion(
        "zone_spread", "视觉区域分布", 3,
        3 if spread >= target else max(0, spread - 1),
        f"信息分布覆盖 {spread} 个主要视觉区域",
    ))
    return AxisResult("balance", "头身脚视觉平衡", 15, criteria)


def completion_axis(
    items: Sequence[Mapping[str, Any]],
    mode: str,
    intent: EvaluationIntent,
) -> AxisResult:
    categories = {category_of(item) for item in items}
    petti_known = find_petticoat(items) is not None or any(
        item.get("petticoat_used") is True for item in main_items(items)
    )
    has_head = bool(categories & HEAD_CATEGORIES)
    has_legs = bool(categories & LEG_CATEGORIES)
    has_shoes = bool(categories & SHOE_CATEGORIES)

    if mode == "light":
        checks = [has_shoes, petti_known]
        label = "轻 Lo 的必要风格信号"
    elif mode in {"ott", "ceremonial"}:
        checks = [has_head, has_legs, has_shoes, petti_known,
                  bool(categories & {"手饰", "颈饰", "包"})]
        label = "高强度搭配的完成部件"
    else:
        checks = [has_head, has_legs, has_shoes, petti_known]
        label = "标准搭配的完成部件"

    awarded = round(6 * sum(checks) / len(checks), 2)
    criteria = [
        criterion(
            "profile_completion", label, 6, awarded,
            f"满足 {sum(checks)}/{len(checks)} 项当前模式要求",
        ),
        criterion(
            "declared_intent", "搭配意图", 4, 4 if intent.explicit else None,
            "由用户明确选择了本次评分模式" if intent.explicit else "本次评分模式尚未由用户确认",
        ),
    ]
    return AxisResult("completion", "完成与精修程度", 10, criteria)
