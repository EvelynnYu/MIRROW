"""Player-facing commands and receipts for CedarToy's ongoing simulation games."""

import json
import re

from .cedartoy_client import CedarToyError, CedarToyRejectedAction


GUIDES = {
    "delve": "下矿探索。handshake defaults 确认开局，dig 下镐，choose A/B/C 回应当前事件，return 回营，"
             "upgrade pickaxe/lantern/rope/backpack 升级，sell common 出售，museum、map 或 journal 查看记录。",
    "burger": "经营汉堡铺。orders 看订单，accept 接单，grill beef/chicken/egg/bacon 烤食材，"
              "flip 编号、wait、take 编号控制火候。build bun lettuce beef bun 按订单从下往上组装，"
              "sauce ketchup light 按要求加酱，check 检查，serve 出餐。auto order 1 可一口气经营一单。",
    "garden_cat": "照顾随现实时间生长的花园。view garden/cat/inventory/shop 看盆栽、猫、库存或商店。"
                  "buy daisy 1 买种子，plant daisy 1 种进一号盆，water 1、treat 1、harvest 1 照料，"
                  "sell all 卖花，buy basic_food 1 买猫粮，refill_food basic/premium 补粮，pet 摸猫。",
}

_COMMANDS = {
    "delve": r"handshake defaults|dig|choose [ABC]|return|upgrade (?:pickaxe|lantern|rope|backpack)|sell common|museum|map|journal",
    "burger": r"orders|accept|grill (?:beef|chicken|egg|bacon)|(?:flip|take) [1-9][0-9]?|wait|"
              r"build(?: [A-Za-z\u4e00-\u9fff_]{1,24}){2,16}|sauce [A-Za-z\u4e00-\u9fff_]{1,24} [A-Za-z\u4e00-\u9fff_]{1,12}|check|serve|auto order 1",
    "garden_cat": r"view (?:garden|cat|inventory|shop)|buy [a-z][a-z0-9_]{0,39} [1-9][0-9]?|"
                  r"plant [a-z][a-z0-9_]{0,39} [1-9][0-9]?|(?:water|harvest|treat) [1-9][0-9]?|sell all|refill_food (?:basic|premium)|pet",
}


def sim_move(game, move, slot):
    command = str(move.get("command") or "").strip()
    if not re.fullmatch(_COMMANDS[game], command):
        raise CedarToyError("invalid_sim_command")
    if game == "garden_cat" and command.startswith("view "):
        return "view", {"slot": slot, "section": command.split()[1]}
    return "cmd", {"slot": slot, "command": command}


def _panel(value):
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict) and isinstance(value.get("card_text"), str):
        return value["card_text"].strip()
    if value:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return ""


def _pots(value):
    return [int(item) for item in value if isinstance(item, int)] if isinstance(value, list) else []


def garden_state_text(raw):
    """Human-readable garden state for AI's move decision; raw state stays in the record."""
    if not isinstance(raw, dict):
        return ""
    garden = raw.get("garden") if isinstance(raw.get("garden"), dict) else {}
    cat = raw.get("cat") if isinstance(raw.get("cat"), dict) else {}
    inventory = raw.get("inventory") if isinstance(raw.get("inventory"), dict) else {}
    parts = [f"天气{raw.get('weather_name') or raw.get('weather') or '未知'}。"]
    for key, label in (("ready_pots", "花已经长成、可以收获的盆："),
                       ("needs_water_pots", "现在需要浇水的盆："),
                       ("empty_pots", "空着的花盆：")):
        if key in garden:
            pots = _pots(garden.get(key))
            parts.append(label + ("、".join(f"{pot}号" for pot in pots) if pots else "无") + "。")
    if garden.get("growing_count"):
        parts.append(f"正在生长的花：{garden['growing_count']}盆。")
    if cat:
        presence = "在园子里" if cat.get("is_present") else "不在园子里"
        parts.append(f"小猫{presence}（心情{cat.get('mood', '未知')}，饥饿{cat.get('hunger', '未知')}）。")
    seeds = inventory.get("seeds") if isinstance(inventory.get("seeds"), dict) else {}
    seed_text = "、".join(f"{name}{count}颗" for name, count in seeds.items() if count) or "没有"
    items = inventory.get("items") if isinstance(inventory.get("items"), dict) else {}
    food = items.get("basic_food")
    parts.append(f"种子：{seed_text}；基础猫粮{'未知' if food is None else str(food) + '份'}；月币{raw.get('money', '未知')}。")
    if raw.get("latest_event"):
        parts.append(f"最近发生：{raw['latest_event']}。")
    return "".join(parts)


def validate_command(game, action, params, raw):
    """Return a human reason when the command cannot work on this visible screen.

    Only validates what the screen states explicitly; unknown fields stay free.
    """
    if game != "garden_cat" or action not in {"cmd", "view"} or not isinstance(raw, dict):
        return ""
    command = str(params.get("command") or "").strip()
    if not command:
        return ""
    garden = raw.get("garden") if isinstance(raw.get("garden"), dict) else {}
    cat = raw.get("cat") if isinstance(raw.get("cat"), dict) else {}
    inventory = raw.get("inventory") if isinstance(raw.get("inventory"), dict) else {}
    if command == "pet" and "is_present" in cat and not cat.get("is_present"):
        return "小猫现在不在园子里，摸不到它。"
    match = re.fullmatch(r"water (\d+)", command)
    if match and "needs_water_pots" in garden:
        if int(match.group(1)) not in _pots(garden.get("needs_water_pots")):
            return f"{match.group(1)}号盆现在不需要浇水。"
    match = re.fullmatch(r"harvest (\d+)", command)
    if match and "ready_pots" in garden:
        if int(match.group(1)) not in _pots(garden.get("ready_pots")):
            return f"{match.group(1)}号盆的花还没长成。"
    match = re.fullmatch(r"plant ([a-z0-9_]+) (\d+)", command)
    if match:
        pot = int(match.group(2))
        if "empty_pots" in garden and pot not in _pots(garden.get("empty_pots")):
            return f"{pot}号盆不是空花盆。"
        seeds = inventory.get("seeds") if isinstance(inventory.get("seeds"), dict) else {}
        if seeds and int(seeds.get(match.group(1)) or 0) <= 0:
            return f"现在没有{match.group(1)}种子。"
    return ""


def player_screen(game, raw):
    if game == "delve":
        try:
            data = json.loads(raw["text"])
        except (KeyError, ValueError, TypeError):
            data = raw
        if not isinstance(data, dict):
            raise CedarToyError("unreadable_delve_screen")
        # The engine also emits debug, companion instructions and raw save
        # state. Only its player panels belong in the Wander experience.
        fields = ("message", "opening", "result_panel", "status_panel", "decision_prompt",
                  "collection_panel", "region_map", "note", "pages", "map_strip")
    elif game == "garden_cat":
        data = raw
        fields = ("message", "summary", "pots", "cat", "care", "flowers", "items", "seeds", "state")
    else:
        data = raw
        fields = ("text",)
    if data.get("ok") is False or data.get("success") is False or data.get("error"):
        raise CedarToyRejectedAction("游戏未执行这一步")
    parts = [_panel(data.get(key)) for key in fields]
    if game == "delve":
        if isinstance(data.get("journal_count"), int):
            parts.insert(0, f"探险手帐共 {data['journal_count']} 页。")
        state = data.get("state")
        if isinstance(state, dict) and state.get("handshake_completed") is False:
            parts.insert(0, "矿井已开，等待 handshake defaults 确认。")
    text = "\n".join(part for part in parts if part)
    if not text:
        raise CedarToyError("game_screen_unavailable")
    return {"text": text[:10000]}
