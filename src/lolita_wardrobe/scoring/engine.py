"""Outfit scoring engine — orchestrates all 4 modules."""

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .structure import score_structure
from .color_harmony import score_color
from .silhouette import score_silhouette
from .elements import score_elements


@dataclass
class ScoreReport:
    total: int = 0
    max_total: int = 100
    grade: str = "N/A"
    overall_comment: str = ""
    module_a: Dict = field(default_factory=dict)
    module_b: Dict = field(default_factory=dict)
    module_c: Dict = field(default_factory=dict)
    module_d: Dict = field(default_factory=dict)
    items_summary: List[str] = field(default_factory=list)
    fatal: bool = False
    fatal_reason: str = ""


def score_outfit(
    items: List[Dict],
    day_temp: float | None = None,
    min_temp: float | None = None,
) -> ScoreReport:
    """Score an outfit (list of wardrobe items).

    Args:
        items: List of wardrobe item dicts from WardrobeDB
        day_temp: Daytime average temperature (required for comfort scoring)
        min_temp: Minimum temperature (required for cold-weather check)

    Returns:
        ScoreReport with total score and per-module breakdown.
    """
    if not items:
        return ScoreReport(
            total=0, fatal=True,
            fatal_reason="搭配为空",
        )

    # Use defaults if weather not provided
    if day_temp is None:
        day_temp = 20
    if min_temp is None:
        min_temp = 10

    # Item summary
    items_summary = [
        f"{it['category']}: {it.get('name') or '(未命名)'} "
        f"[{it.get('primary_color', '?')}] "
        f"{' '.join(it.get('style_tags', []))}"
        for it in items
    ]

    # Module A: Structure & Comfort (35)
    a = score_structure(items, day_temp, min_temp)
    if a.get("fatal") or (a.get("a1", {}).get("fatal")):
        return ScoreReport(
            total=0, fatal=True,
            fatal_reason="; ".join(a.get("a1", {}).get("penalties", ["结构错误"])),
            module_a=a,
            items_summary=items_summary,
        )

    # Module B: Color Harmony (30)
    b = score_color(items)

    # Module C: Silhouette (25)
    c = score_silhouette(items)

    # Module D: Elements (10)
    d = score_elements(items)

    total = a["score"] + b["score"] + c["score"] + d["score"]

    # Grade
    if total >= 85:
        grade = "A — 优秀搭配"
    elif total >= 70:
        grade = "B — 良好搭配"
    elif total >= 55:
        grade = "C — 及格，有改进空间"
    elif total >= 40:
        grade = "D — 搭配存在明显问题"
    else:
        grade = "E — 不推荐"

    return ScoreReport(
        total=total,
        max_total=100,
        grade=grade,
        overall_comment=_gen_overall(total, grade, a, b, c, d),
        module_a=a,
        module_b=b,
        module_c=c,
        module_d=d,
        items_summary=items_summary,
    )


def _gen_overall(total: int, grade: str, a: dict, b: dict, c: dict, d: dict) -> str:
    """Generate a natural-language overall summary."""
    parts = []

    # Find the weakest module
    modules = [
        ("结构", a.get("score", 0), a.get("max", 35)),
        ("色彩", b.get("score", 0), b.get("max", 30)),
        ("版型", c.get("score", 0), c.get("max", 25)),
        ("风格", d.get("score", 0), d.get("max", 10)),
    ]
    modules.sort(key=lambda x: x[1] / x[2])
    weakest = modules[0]

    if total >= 85:
        parts.append("整体来看这套搭配很出色，")
    elif total >= 70:
        parts.append("这套搭配整体还不错，")
    elif total >= 55:
        parts.append("搭配方向是对的，但还有优化空间，")
    else:
        parts.append("这套搭配问题比较多，")

    # Mention weakest area
    ratio = weakest[1] / weakest[2]
    if ratio < 0.4:
        parts.append(f"主要是{weakest[0]}部分扣分较多，这块需要优先调整。")
    elif ratio < 0.65:
        parts.append(f"{weakest[0]}方面稍微弱了一点，微调一下就能提分。")
    else:
        parts.append("各方面都还比较均衡。")

    # Mention strongest area
    strongest = max(modules, key=lambda x: x[1] / x[2])
    if strongest[1] / strongest[2] >= 0.85:
        parts.append(f"{strongest[0]}是亮点，继续保持~")

    # Specific tip
    if a.get("a2") and a["a2"].get("score", 0) <= 8:
        parts.append("舒适度偏低，换件厚度更合适的单品吧。")
    if "风格冲突" in str(d.get("details", [])):
        parts.append("风格统一性能直接提升整体观感，考虑换成同风格的单品。")

    return "".join(parts)


def score_outfit_with_weather(
    items: List[Dict],
    weather_data: Dict,
) -> ScoreReport:
    """Score an outfit with weather data from wardrobe weather cache.

    Args:
        items: List of wardrobe item dicts
        weather_data: Weather data dict with temp_avg_day, temp_low fields
    """
    day_temp = float(weather_data.get("temp_avg_day", 20))
    min_temp = float(weather_data.get("temp_low", 10))
    return score_outfit(items, day_temp, min_temp)
