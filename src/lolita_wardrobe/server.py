"""Lolita Wardrobe MCP Server — FastMCP entry point.
Run:
    python -m lolita_wardrobe.server          # stdio transport (default)
    python -m lolita_wardrobe.server --http   # streamable-http transport
"""

import argparse
from contextlib import asynccontextmanager
import json
import logging

from mcp.server.fastmcp import FastMCP

from .card_format import CardPhotos
from .inventory_tools import ScoringDetails, register_inventory_tools
from .portable_vision import register_vision_tools
from .portable_weidian import register_weidian_tools
from .card_tools import register_card_tools
from .config import load_config
from .wardrobe_db import (
    WardrobeDB, CLOTHING_CATEGORIES, CATEGORY_DESCRIPTIONS,
    COLORS_10, STYLE_TAGS, validate_item_data,
)
from .weather import fetch_weather

logger = logging.getLogger(__name__)

# ── Init ────────────────────────────────────────────────────────

config = load_config()
db = WardrobeDB(config["database"]["path"])

@asynccontextmanager
async def wardrobe_lifespan(_server):
    await db.init()
    try:
        yield {}
    finally:
        await db.close()


mcp = FastMCP(
    "Lolita Wardrobe",
    host=config["server"]["host"],
    port=config["server"]["port"],
    lifespan=wardrobe_lifespan,
)

# ── Startup ─────────────────────────────────────────────────────

ensure_init = db.init
photos = CardPhotos(config["media"]["directory"])
register_card_tools(mcp, db, ensure_init, photos.directory)
register_inventory_tools(mcp, db, photos)
register_vision_tools(mcp, db, ensure_init, photos)
register_weidian_tools(mcp, db, ensure_init, photos)


# ═════════════════════════════════════════════════════════════════
# MCP Tools
# ═════════════════════════════════════════════════════════════════


@mcp.tool()
async def wardrobe_preview_taobao(share_text: str) -> dict:
    """Read an official Taobao or Tmall share link on this computer and preview its product and style photos."""
    from .taobao_public import read_public_product
    return await read_public_product(share_text)


@mcp.tool()
async def wardrobe_add(
    name: str = "",
    category: str = "",
    image_path: str = "",
    primary_color: str = "",
    secondary_color: str = "",
    style_tags: str = "",
    temperature_score: int = 0,
    description: str = "",
    sleeve_length: str = "",
    sleeve_style: str = "",
    visual_weight: str = "",
    is_transparent_or_crop: bool = False,
    skirt_length: str = "",
    thickness: str = "",
    fabric_type: str = "",
    pattern_element: str = "",
    pattern_atmosphere: str = "",
    pattern_colors: str = "",
    heel_height: str = "",
    toe_shape: str = "",
    shoe_element: str = "",
    accessory_type: str = "",
    set_name: str = "",
    wear_preferences: str = "",
    series_name: str = "",
    variant_label: str = "",
    details: ScoringDetails | None = None,
) -> str:
    """Add a wardrobe item. Only 'category' is required — all other fields are optional.

    Args:
        name: Item name (optional, can be null)
        category: Required. One of: 衬裙,裙撑,打底裙,衬衫,内搭,外搭,外套,JSK,OP,SK,腰封,胸衣,围裙,罩裙,假发,袜子,鞋,头饰,耳饰,颈饰,手饰,包
        image_path: Local photo identifier returned by wardrobe_store_photo
        primary_color: Main color, one of 红橙黄绿蓝紫粉棕黑白
        secondary_color: Secondary color
        style_tags: Comma-separated style tags, e.g. "甜美,优雅"
        temperature_score: Temperature rating 1-10
        description: Free-text description
        sleeve_length: 短袖/中袖/长袖 (OP/衬衫), 短袖/长袖 (外搭/外套)
        sleeve_style: 窄型袖/小姬袖/大姬袖 (内搭/衬衫/OP), 窄袖/常规袖/宽袖 (外搭/外套)
        visual_weight: Visual weight 高/中/低
        is_transparent_or_crop: True if transparent or cropped (内搭 only)
        skirt_length: 短裙/中裙/长裙
        thickness: 薄/中/厚
        fabric_type: 纯色/柄图
        pattern_element: Print motif (e.g. 草莓, 松鼠)
        pattern_atmosphere: Print atmosphere (e.g. 甜系, 暗黑)
        pattern_colors: Comma-separated colors extracted from print
        heel_height: 平底/低跟/中跟/高跟 (shoes only)
        toe_shape: 尖头/圆头/方头 (shoes only)
        shoe_element: Shoe decorative element
        accessory_type: 头饰/耳饰/颈饰/手饰
        wear_preferences: JSON string of user preferences
    """
    await ensure_init()

    data = {
        "name": name or None,
        "category": category,
        "image_path": image_path or None,
        "primary_color": primary_color or None,
        "secondary_color": secondary_color or None,
        "style_tags": [t.strip() for t in style_tags.split(",") if t.strip()] if style_tags else [],
        "temperature_score": int(temperature_score) if temperature_score else None,
        "description": description or None,
        "sleeve_length": sleeve_length or None,
        "sleeve_style": sleeve_style or None,
        "visual_weight": visual_weight or None,
        "is_transparent_or_crop": bool(is_transparent_or_crop),
        "skirt_length": skirt_length or None,
        "thickness": thickness or None,
        "fabric_type": fabric_type or None,
        "pattern_element": pattern_element or None,
        "pattern_atmosphere": pattern_atmosphere or None,
        "pattern_colors": [c.strip() for c in pattern_colors.split(",") if c.strip()] if pattern_colors else [],
        "heel_height": heel_height or None,
        "toe_shape": toe_shape or None,
        "shoe_element": shoe_element or None,
        "accessory_type": accessory_type or None,
        "set_name": set_name or None,
        "series_name":series_name or None,
        "variant_label":variant_label or None,
        "wear_preferences": None,
    }

    if wear_preferences:
        preferences = json.loads(wear_preferences)
        if not isinstance(preferences, dict):
            raise ValueError("wear_preferences must be a JSON object")
        data["wear_preferences"] = preferences
    if image_path:
        photos.read(image_path)
    if details:
        data.update(details.model_dump(exclude_unset=True))
    errors = validate_item_data(data)
    if errors:
        return f"Validation errors: {'; '.join(errors)}"

    item = await db.add_item(data)
    return _format_item(item, f"Created item {item['id']}")


@mcp.tool()
async def wardrobe_get(item_id: str = "") -> str:
    """Get a single wardrobe item by ID.

    Args:
        item_id: The item ID
    """
    await ensure_init()
    item = await db.get_item(item_id)
    if not item:
        return f"Item {item_id} not found"
    return _format_item(item, f"Item {item_id}")


@mcp.tool()
async def wardrobe_list(category: str = "", sort_by: str = "created_at", limit: int = 100, offset: int = 0) -> str:
    """List wardrobe items, optionally filtered by category.

    Args:
        category: Filter by category (衬裙/裙撑/打底裙/衬衫/内搭/外搭/外套/JSK/OP/SK/腰封/胸衣/围裙/罩裙/假发/袜子/鞋/头饰/耳饰/颈饰/手饰/包), leave empty for all
        sort_by: Sort field (created_at, updated_at, name)
        limit: Max items to return
        offset: Pagination offset
    """
    await ensure_init()
    items = await db.list_items(category=category, sort_by=sort_by, limit=limit, offset=offset)
    if not items:
        return "No items found."

    lines = [f"Wardrobe items ({len(items)})" + (f" in {category}" if category else "") + ":"]
    for item in items:
        name = item.get("name") or "(unnamed)"
        cat = item["category"]
        color = item.get("primary_color", "") or ""
        color_dot = f" [{color}]" if color else ""
        style_tags = item.get("style_tags", [])
        tags_str = f" {' '.join(style_tags)}" if style_tags else ""
        img = " 📷" if item.get("image_path") else ""
        lines.append(f"  {item['id']} | {cat} | {name}{color_dot}{tags_str}{img}")
    return "\n".join(lines)


@mcp.tool()
async def wardrobe_update(
    item_id: str = "",
    name: str = "",
    category: str = "",
    image_path: str = "",
    primary_color: str = "",
    secondary_color: str = "",
    style_tags: str = "",
    temperature_score: int = 0,
    description: str = "",
    sleeve_length: str = "",
    sleeve_style: str = "",
    visual_weight: str = "",
    is_transparent_or_crop: bool | None = None,
    skirt_length: str = "",
    thickness: str = "",
    fabric_type: str = "",
    pattern_element: str = "",
    pattern_atmosphere: str = "",
    pattern_colors: str = "",
    heel_height: str = "",
    toe_shape: str = "",
    shoe_element: str = "",
    accessory_type: str = "",
    set_name: str = "",
    series_name: str = "",
    variant_label: str = "",
    details: ScoringDetails | None = None,
) -> str:
    """Update a wardrobe item. Only the fields you specify will be changed.

    Args:
        item_id: The item ID to update (required)
        (all other fields are optional — omitted fields keep their current value)
    """
    await ensure_init()

    data = {}
    if name: data["name"] = name
    if category: data["category"] = category
    if image_path:
        photos.read(image_path)
        data["image_path"] = image_path
    if primary_color: data["primary_color"] = primary_color
    if secondary_color: data["secondary_color"] = secondary_color
    if style_tags: data["style_tags"] = [t.strip() for t in style_tags.split(",") if t.strip()]
    if temperature_score: data["temperature_score"] = int(temperature_score)
    if description: data["description"] = description
    if sleeve_length: data["sleeve_length"] = sleeve_length
    if sleeve_style: data["sleeve_style"] = sleeve_style
    if visual_weight: data["visual_weight"] = visual_weight
    if is_transparent_or_crop is not None:
        data["is_transparent_or_crop"] = is_transparent_or_crop
    if skirt_length: data["skirt_length"] = skirt_length
    if thickness: data["thickness"] = thickness
    if fabric_type: data["fabric_type"] = fabric_type
    if pattern_element: data["pattern_element"] = pattern_element
    if pattern_atmosphere: data["pattern_atmosphere"] = pattern_atmosphere
    if pattern_colors: data["pattern_colors"] = [c.strip() for c in pattern_colors.split(",") if c.strip()]
    if heel_height: data["heel_height"] = heel_height
    if toe_shape: data["toe_shape"] = toe_shape
    if shoe_element: data["shoe_element"] = shoe_element
    if accessory_type: data["accessory_type"] = accessory_type
    if set_name: data["set_name"] = set_name
    if series_name: data["series_name"] = series_name
    if variant_label: data["variant_label"] = variant_label

    if details:
        data.update(details.model_dump(exclude_unset=True))

    if not data:
        return "No fields to update."

    item = await db.update_item(item_id, data)
    if not item:
        return f"Item {item_id} not found"
    return _format_item(item, f"Updated item {item_id}")


@mcp.tool()
async def wardrobe_delete(item_id: str = "") -> str:
    """Delete a wardrobe item by ID.

    Args:
        item_id: The item ID to delete
    """
    await ensure_init()
    deleted = await db.delete_item(item_id)
    return f"Deleted item {item_id}" if deleted else f"Item {item_id} not found"


@mcp.tool()
async def wardrobe_search(query: str = "", color: str = "", style: str = "", category: str = "", limit: int = 50) -> str:
    """Search wardrobe items by name, color, style tag, or category.

    Args:
        query: Search in name, description, and pattern element
        color: Filter by primary or secondary color
        style: Filter by style tag (e.g. 甜美, 哥特)
        category: Filter by category
        limit: Max results
    """
    await ensure_init()
    items = await db.search_items(query=query, color=color, style=style, category=category, limit=limit)

    if not items:
        return "No matching items."

    lines = [f"Search results ({len(items)}):"]
    for item in items:
        name = item.get("name") or "(unnamed)"
        cat = item["category"]
        color = item.get("primary_color", "") or ""
        color_dot = f" [{color}]" if color else ""
        lines.append(f"  {item['id']} | {cat} | {name}{color_dot}")
    return "\n".join(lines)


@mcp.tool()
async def wardrobe_stats() -> str:
    """Get wardrobe statistics: item counts by category."""
    await ensure_init()
    stats = await db.get_stats()
    lines = [f"Wardrobe stats — {stats['total']} items total:\n"]
    for cat in CLOTHING_CATEGORIES:
        count = stats.get(cat, 0)
        desc = CATEGORY_DESCRIPTIONS.get(cat, "")
        bar = "▓" * min(count, 20)
        lines.append(f"  {cat:6s} {count:3d} {bar}  {desc}")
    return "\n".join(lines)


@mcp.tool()
async def wardrobe_score(item_ids: str = "", city: str = "") -> str:
    """Score an outfit combination. Provide comma-separated item IDs to score how well
    they work together. Uses weather data for comfort scoring.

    Args:
        item_ids: Comma-separated list of wardrobe item IDs (e.g. "abc123,def456")
        city: City for weather data (uses default if empty)
    """
    await ensure_init()

    ids = [i.strip() for i in item_ids.split(",") if i.strip()]
    if len(ids) < 2:
        return "Please provide at least 2 item IDs to score."

    items = []
    for iid in ids:
        item = await db.get_item(iid)
        if not item:
            return f"Item {iid} not found"
        items.append(item)

    # Get weather if city provided
    day_temp = 20
    min_temp = 10
    city = (city or config["weather"]["default_city"]).strip()
    if city:
        cached = await db.get_weather(city)
        if cached:
            day_temp = float(cached.get("temp_avg_day", 20))
            min_temp = float(cached.get("temp_low", 10))

    from .scoring.engine import score_outfit
    report = score_outfit(items, day_temp, min_temp)

    return _format_score_report(report) + (f"\nWeather: cached observation for {city}" if city and cached else "\nWeather: reference temperatures (20/10 °C)")


@mcp.tool()
async def wardrobe_score_v2(
    item_ids: str = "", mode: str = "standard", occasion: str = ""
) -> str:
    """Evaluate an explicitly selected Lolita coordinate with the v2 fashion rubric.

    This is an invitation-scoped evaluator: pass only the item IDs selected for the
    current wardrobe session. It does not use weather or inspect unrelated items.

    Args:
        item_ids: Comma-separated IDs selected by the user for this evaluation
        mode: light/standard/old_school/ott/ceremonial
        occasion: Optional occasion supplied by the user
    """
    await ensure_init()
    ids = list(dict.fromkeys(
        item_id.strip() for item_id in item_ids.split(",") if item_id.strip()
    ))
    if not ids:
        return "Please provide at least 1 selected item ID to evaluate."

    items = await db.get_items(ids)
    found_ids = {item["id"] for item in items}
    missing = [item_id for item_id in ids if item_id not in found_ids]
    if missing:
        return f"Item(s) not found: {', '.join(missing)}"

    from .scoring.v2 import EvaluationIntent, assess_outfit

    intent = EvaluationIntent(mode=mode, occasion=occasion or None, explicit=True)
    report = assess_outfit(items, intent).as_dict()
    report["intent"] = {
        "mode": intent.normalized_mode(), "occasion": occasion or None
    }
    report["items_summary"] = [
        {"id": item["id"], "name": item.get("name"), "category": item["category"]}
        for item in items
    ]
    from .scoring.v2_injection import build_assessment_event
    report["invitation"] = build_assessment_event(
        report,
        items,
        mode=intent.normalized_mode(),
        occasion=occasion or None,
    )
    return json.dumps(report, ensure_ascii=False, indent=2)


@mcp.tool()
async def weather_get(city: str = "") -> str:
    """Get current weather for a city. Results are cached for 3 hours.

    Uses the free wttr.in API — no API key needed.

    Args:
        city: City name in Chinese or English (e.g. 北京, Shanghai)
    """
    await ensure_init()

    city = (city or config["weather"]["default_city"]).strip()
    if not city:
        raise ValueError("请先指定城市")

    # Check cache
    cached = await db.get_weather(city)
    if cached:
        from datetime import datetime, timezone
        cached_at = cached.pop("_cached_at", "")
        try:
            cached_dt = datetime.fromisoformat(cached_at)
            age_hours = (datetime.now(timezone.utc) - cached_dt).total_seconds() / 3600
            ttl = config["weather"]["cache_ttl_hours"]
            if age_hours < ttl:
                return _format_weather(cached, f"Weather for {city} (cached {age_hours:.1f}h ago)")
        except (ValueError, TypeError):
            pass

    # Fetch fresh
    try:
        data = await fetch_weather(city)
        await db.set_weather(city, data)
        return _format_weather(data, f"Weather for {city}")
    except Exception as e:
        # Return cached data as fallback even if expired
        if cached:
            return _format_weather(cached, f"Weather for {city} (stale cache, refresh failed: {e})")
        return f"Failed to fetch weather for {city}: {e}"


@mcp.tool()
async def weather_set_city(city: str = "") -> str:
    """Set the default city for weather queries. Also fetches current weather.

    Args:
        city: City name (e.g. 北京, 上海, 杭州)
    """
    await ensure_init()
    city = city.strip()
    if not city:
        raise ValueError("请先指定城市")
    data = await fetch_weather(city)
    config["weather"]["default_city"] = city
    await db.set_weather(city, data)
    return _format_weather(data, f"Default city set to {city}. Current weather:")


# ═════════════════════════════════════════════════════════════════
# Formatters
# ═════════════════════════════════════════════════════════════════

def _format_item(item: dict, header: str) -> str:
    name = item.get("name") or "(unnamed)"
    lines = [f"{header}", f"  Name: {name}", f"  Category: {item['category']}"]

    if item.get("description"):
        lines.append(f"  Description: {item['description']}")
    if item.get("image_path"):
        lines.append(f"  Image: {item['image_path']}")
    if item.get("primary_color"):
        secondary = f" / {item['secondary_color']}" if item.get("secondary_color") else ""
        lines.append(f"  Color: {item['primary_color']}{secondary}")
    if item.get("style_tags"):
        lines.append(f"  Style: {', '.join(item['style_tags'])}")
    if item.get("temperature_score"):
        stars = "★" * item["temperature_score"] + "☆" * (10 - item["temperature_score"])
        lines.append(f"  Temperature: {stars} ({item['temperature_score']}/10)")

    # Type-specific fields
    if item.get("sleeve_length"):
        lines.append(f"  Sleeve Length: {item['sleeve_length']}")
    if item.get("sleeve_style"):
        lines.append(f"  Sleeve Style: {item['sleeve_style']}")
    if item.get("skirt_length"):
        lines.append(f"  Skirt Length: {item['skirt_length']}")
    if item.get("visual_weight"):
        lines.append(f"  Visual Weight: {item['visual_weight']}")
    if item.get("is_transparent_or_crop"):
        lines.append("  ⚠ Transparent/Crop (cannot be worn alone)")
    if item.get("thickness"):
        lines.append(f"  Thickness: {item['thickness']}")
    if item.get("fabric_type"):
        lines.append(f"  Fabric: {item['fabric_type']}")
    if item.get("pattern_element"):
        atmosphere = f" ({item['pattern_atmosphere']})" if item.get("pattern_atmosphere") else ""
        lines.append(f"  Pattern: {item['pattern_element']}{atmosphere}")
    if item.get("heel_height"):
        lines.append(f"  Heel: {item['heel_height']}")
    if item.get("toe_shape"):
        lines.append(f"  Toe: {item['toe_shape']}")
    if item.get("accessory_type"):
        lines.append(f"  Accessory Type: {item['accessory_type']}")

    return "\n".join(lines)


def _format_weather(data: dict, header: str) -> str:
    lines = [header]
    lines.append(f"  Status: {data.get('status', '?')}")
    lines.append(f"  High: {data.get('temp_high', '?')}°C ({data.get('temp_high_period', '')})")
    lines.append(f"  Low: {data.get('temp_low', '?')}°C ({data.get('temp_low_period', '')})")
    lines.append(f"  Day Average: {data.get('temp_avg_day', '?')}°C")
    if data.get("humidity"):
        lines.append(f"  Humidity: {data['humidity']}%")
    if data.get("wind_speed"):
        lines.append(f"  Wind: {data['wind_speed']} km/h")
    return "\n".join(lines)


def _format_score_report(report) -> str:
    """Format a ScoreReport into readable text."""
    if report.fatal:
        return f"搭配结构检查未通过：{report.fatal_reason}"
    lines = [
        f"═══ 穿搭评分: {report.total}/100 — {report.grade} ═══",
        "",
        "搭配单品:",
    ]
    for s in report.items_summary:
        lines.append(f"  · {s}")
    lines.append("")

    # Module A
    a = report.module_a
    a1 = a.get("a1", {})
    a2 = a.get("a2", {})
    lines.append(f"模块A 结构+舒适: {a['score']}/{a['max']}")
    if a1.get("penalties"):
        for p in a1["penalties"]:
            lines.append(f"  ❌ {p}")
    if a1.get("warnings"):
        for w in a1["warnings"]:
            lines.append(f"  ⚠️ {w}")
    if a2:
        lines.append(f"  舒适度: {a2['score']}/15 (SUM={a2['sum']}, 气温{int(a2['day_temp'])}°C 理想{a2['ideal_range']})")
        lines.append(f"  → {a2['note']}")
    lines.append("")

    # Module B
    b = report.module_b
    lines.append(f"模块B 色彩和谐: {b['score']}/{b['max']} — {b.get('scheme', '')}")
    for d in b.get("details", []):
        prefix = "  ✅" if d.startswith("+") else ("  ❌" if d.startswith("-") or d.startswith("饱和") or d.startswith("撞色") else "  ·")
        lines.append(f"{prefix} {d}")
    lines.append("")

    # Module C
    c = report.module_c
    c1 = c.get("c1", {})
    c2 = c.get("c2", {})
    lines.append(f"模块C 版型层次: {c['score']}/{c['max']}")
    lines.append(f"  重心: {c1.get('match', '?')} (上={c1.get('upper', '?')}, 下={c1.get('lower', '?')})")
    lines.append(f"  层次: {c2.get('detail', '?')} ({c2.get('score')}/{c2.get('max')})")
    lines.append("")

    # Module D
    d = report.module_d
    lines.append(f"模块D 风格元素: {d['score']}/{d['max']}")
    for dt in d.get("details", []):
        prefix = "  ✅" if "+" in dt else ("  ❌" if "-" in dt else "  ·")
        lines.append(f"{prefix} {dt}")

    lines.append("")
    lines.append(f"总分: {report.total}/100 [{report.grade}]")
    return "\n".join(lines)


# ═════════════════════════════════════════════════════════════════
# Entry point
# ═════════════════════════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(description="Lolita Wardrobe MCP Server")
    parser.add_argument("--http", action="store_true", help="Use streamable-http transport instead of stdio")
    args = parser.parse_args()

    transport = "streamable-http" if args.http else config["server"]["transport"]

    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logger.info(f"Starting Lolita Wardrobe MCP server (transport={transport})")
    mcp.run(transport=transport)


if __name__ == "__main__":
    main()
