"""Structural validity and silhouette rules for Lolita scoring v2."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .v2_contracts import AxisResult, ValidityResult, criterion


MAIN_CATEGORIES = {"JSK", "OP", "SK", "salopette", "SALOPETTE"}
TOP_CATEGORIES = {"衬衫", "上衣", "针织上衣", "cutsew"}
INNER_CATEGORIES = {"内搭"}
COVER_CATEGORIES = {"外搭", "外套", "马甲", "斗篷"}
BODICE_CATEGORIES = {"胸衣"}
OVERLAY_CATEGORIES = {"腰封", "胸衣", "围裙", "罩裙"}
PETTICOAT_CATEGORIES = {"裙撑", "petticoat", "Petticoat"}
HEAD_CATEGORIES = {"头饰"}
LEG_CATEGORIES = {"袜子"}
SHOE_CATEGORIES = {"鞋"}

VOLUME = {
    "none": 0, "low": 1, "medium": 2, "high": 3, "extra": 4,
    "无": 0, "低": 1, "中": 2, "高": 3, "超大": 4,
}
SLEEVE_VOLUME = {
    "窄型袖": 1, "常规袖": 2, "小姬袖": 3, "泡泡袖": 3,
    "飞袖": 3, "大姬袖": 4, "mini袖": 1,
}
SLEEVE_CAPACITY = {"窄袖": 1, "常规袖": 2, "宽袖": 4, "斗篷": 5}
DECOR = {
    "minimal": 1, "light": 1, "medium": 2, "rich": 3, "ornate": 4,
    "简洁": 1, "轻": 1, "中": 2, "华丽": 3, "繁复": 4,
}


def category_of(item: Mapping[str, Any]) -> str:
    return str(item.get("category") or "")


def main_items(items: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [item for item in items if category_of(item) in MAIN_CATEGORIES]


def find_petticoat(items: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    for item in items:
        if category_of(item) in PETTICOAT_CATEGORIES:
            return item
        if category_of(item) == "衬裙" and item.get("foundation_role") == "petticoat":
            return item
    return None


def check_validity(items: Sequence[Mapping[str, Any]]) -> ValidityResult:
    reasons: list[str] = []
    unknowns: list[str] = []
    mains = main_items(items)
    if not mains:
        return ValidityResult("invalid", ["缺少主体裙装"], [])
    if len(mains) > 1:
        return ValidityResult("invalid", ["存在多个互斥主体裙装"], [])

    main = mains[0]
    category = category_of(main)
    tops = [item for item in items if category_of(item) in TOP_CATEGORIES]
    inners = [item for item in items if category_of(item) in INNER_CATEGORIES]
    covers = [item for item in items if category_of(item) in COVER_CATEGORIES]
    torso_layers = covers + [item for item in items if category_of(item) in BODICE_CATEGORIES]
    if category in {'JSK', 'OP'} and any(category_of(item) in BODICE_CATEGORIES for item in items):
        reasons.append('紧身胸衣是独立上衣，不作为 JSK／OP 的外罩层；可改配 SK 或在胸衣内穿衬衫／内搭')

    if category == "SK":
        # Legacy transparency defaults are not positive evidence of coverage.
        opaque_top = bool(tops) or any(item.get("covers_torso") is True and not bool(item.get("is_transparent_or_crop")) for item in inners)
        explicit_cover = any(item.get("covers_torso") is True for item in torso_layers)
        if not opaque_top and not explicit_cover:
            if any(item.get("covers_torso") is None for item in torso_layers + [i for i in inners if not bool(i.get('is_transparent_or_crop'))]):
                unknowns.append("SK 的内搭、外层或胸衣是否能完整覆盖上半身尚未确认")
            else:
                reasons.append("SK 缺少可独立完成上半身覆盖的上衣")

    if category == "JSK" and not tops and not inners:
        blouseless_ok = main.get("blouseless_ok")
        if blouseless_ok is False:
            reasons.append("该 JSK 已标记为不适合无衬衫穿着")
        elif blouseless_ok is None:
            unknowns.append("无法确认该 JSK 的领口和肩带是否适合单穿")

    if find_petticoat(items) is None and main.get("petticoat_used") is not True:
        unknowns.append("未确认裙撑及其与裙摆的适配关系")

    if reasons:
        return ValidityResult("invalid", reasons, unknowns)
    if unknowns:
        return ValidityResult("needs_confirmation", [], unknowns)
    return ValidityResult("valid", [], [])


def silhouette_axis(items: Sequence[Mapping[str, Any]]) -> AxisResult:
    main = main_items(items)[0]
    petti = find_petticoat(items)
    criteria = [criterion("main_grammar", "主体结构", 6, 6, "主体裙装结构成立")]

    intended_shape = main.get("intended_petticoat_shape")
    actual_shape = (petti or {}).get("petticoat_shape") or main.get("actual_petticoat_shape")
    if intended_shape and actual_shape:
        compatible = intended_shape == actual_shape or {
            intended_shape, actual_shape
        } <= {"bell", "cupcake"}
        criteria.append(criterion(
            "petticoat_shape", "裙撑形状", 10, 10 if compatible else 2,
            "裙撑形状与裙摆意图匹配" if compatible else "裙撑形状与裙摆意图不匹配",
        ))
    else:
        criteria.append(criterion("petticoat_shape", "裙撑形状", 10, None, "缺少裙撑形状证据"))

    intended_volume = VOLUME.get(str(main.get("skirt_capacity")))
    actual_volume = VOLUME.get(str(
        (petti or {}).get("petticoat_volume") or main.get("actual_petticoat_volume")
    ))
    if intended_volume is not None and actual_volume is not None:
        gap = abs(intended_volume - actual_volume)
        awarded = 6 if gap == 0 else 4 if gap == 1 else 1
        criteria.append(criterion("volume", "裙摆容量", 6, awarded, f"裙撑与裙摆容量差 {gap} 级"))
    else:
        criteria.append(criterion("volume", "裙摆容量", 6, None, "缺少裙摆容量或裙撑蓬度证据"))

    visibility = (
        main.get("petticoat_visibility")
        or (petti or {}).get("petticoat_visibility")
        or (petti or {}).get("visibility")
    )
    if visibility:
        awarded = 4 if visibility in {"hidden", "intentional", "不露", "有意露出"} else 1
        criteria.append(criterion("foundation_finish", "裙撑收边", 4, awarded, f"裙撑可见状态：{visibility}"))
    else:
        criteria.append(criterion("foundation_finish", "裙撑收边", 4, None, "无法确认裙撑是否意外露边"))

    layered = [item for item in items if category_of(item) in COVER_CATEGORIES]
    if not layered:
        criteria.append(criterion("layer_fit", "袖型与外层", 4, 4, "没有需要检查的外层袖管"))
    else:
        inner_sleeves = [
            SLEEVE_VOLUME.get(str(item.get("sleeve_style")))
            for item in items if category_of(item) not in COVER_CATEGORIES
        ]
        outer_caps = [
            SLEEVE_CAPACITY.get(str(item.get("sleeve_style"))) for item in layered
        ]
        known_inner = [value for value in inner_sleeves if value is not None]
        known_outer = [value for value in outer_caps if value is not None]
        if known_inner and known_outer:
            fits = max(known_inner) <= max(known_outer)
            criteria.append(criterion(
                "layer_fit", "袖型与外层", 4, 4 if fits else 1,
                "袖量与外层空间兼容" if fits else "内层袖量超过外层容纳能力",
            ))
        else:
            criteria.append(criterion("layer_fit", "袖型与外层", 4, None, "缺少袖量或外层容量证据"))

    return AxisResult("silhouette", "廓形与结构表达", 30, criteria)
