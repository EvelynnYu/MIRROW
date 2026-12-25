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
    "garden_cat": "照顾随现实时间生长的花园。view garden/cat/inventory/shop/letters/journal/encyclopedia/collectibles/cottage 看详情。"
                  "buy <ID> <数量> 或 buy_multi daisy=2 basic_food=3 采购，plant <花> <盆号> 种花，water <盆号|all> 浇水，"
                  "treat <盆号> 治虫，clear <盆号> 清枯花，harvest <盆号|all> 收花，sell all 卖花，buy_pot 买新花盆，"
                  "refill_food basic/premium 补粮，refill_water 添水，give_treat 喂零食，pet 摸猫，play ball/feather 陪玩，"
                  "adopt <名字> 正式收养取名，rename_cat <名字> 改名。",
}

_COMMANDS = {
    "delve": r"handshake defaults|dig|choose [ABC]|return|upgrade (?:pickaxe|lantern|rope|backpack)|sell common|museum|map|journal",
    "burger": r"orders|accept|grill (?:beef|chicken|egg|bacon)|(?:flip|take) [1-9][0-9]?|wait|"
              r"build(?: [A-Za-z\u4e00-\u9fff_]{1,24}){2,16}|sauce [A-Za-z\u4e00-\u9fff_]{1,24} [A-Za-z\u4e00-\u9fff_]{1,12}|check|serve|auto order 1",
    "garden_cat": r"view (?:garden|cat|inventory|shop|letters|journal|encyclopedia|collectibles|cottage|bouquets|flower_shop)|"
                  r"buy [a-z][a-z0-9_]{0,39} [1-9][0-9]?|"
                  r"buy_multi(?: [a-z][a-z0-9_]{0,39}=[1-9][0-9]?){1,6}|"
                  r"plant [a-z][a-z0-9_]{0,39} [1-9][0-9]?|"
                  r"(?:water|harvest) (?:all|[1-9][0-9]?)|"
                  r"(?:treat|clear) [1-9][0-9]?|"
                  r"buy_pot|sell all|sell [a-z][a-z0-9_]{0,39}(?: [1-9][0-9]?)?|"
                  r"arrange [a-z][a-z0-9_]{0,39}|remove_vase [1-9][0-9]?|"
                  r"(?:refill_food|switch_food) (?:basic|premium)|"
                  r"refill_water|give_treat|pet|play (?:ball|feather)|"
                  r"adopt(?: [^\s\r\n;]{1,20})?|rename_cat [^\s\r\n;]{1,20}",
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


def _garden_state(raw):
    if not isinstance(raw, dict):
        return {}
    nested = raw.get("state")
    if isinstance(nested, dict) and any(
        key in nested for key in ("garden", "cat", "inventory", "money", "weather", "weather_name")
    ):
        return nested
    return raw


def garden_state_text(raw):
    """Human-readable garden state for AI's move decision; raw state stays in the record."""
    if not isinstance(raw, dict):
        return ""
    state = _garden_state(raw)
    garden = state.get("garden") if isinstance(state.get("garden"), dict) else {}
    cat = state.get("cat") if isinstance(state.get("cat"), dict) else {}
    inventory = state.get("inventory") if isinstance(state.get("inventory"), dict) else {}
    parts = [f"天气{state.get('weather_name') or state.get('weather') or '未知'}。"]
    for key, label in (("ready_pots", "花已经长成、可以收获的盆："),
                       ("needs_water_pots", "现在需要浇水的盆："),
                       ("empty_pots", "空着的花盆：")):
        if key in garden:
            pots = _pots(garden.get(key))
            parts.append(label + ("、".join(f"{pot}号" for pot in pots) if pots else "无") + "。")
    pest_pots = _pots(garden.get("pest_pots"))
    if pest_pots:
        parts.append("长虫暂停生长、需 treat 治疗的盆：" + "、".join(f"{pot}号" for pot in pest_pots) + "。")
    withered_pots = _pots(garden.get("withered_pots"))
    if withered_pots:
        parts.append("枯萎需 clear 清理的盆：" + "、".join(f"{pot}号" for pot in withered_pots) + "。")
    if garden.get("growing_count"):
        parts.append(f"正在生长的花：{garden['growing_count']}盆。")
    if cat:
        cat_name = str(cat.get("name") or "小猫").strip() or "小猫"
        presence = "在园子里" if cat.get("is_present") else "不在园子里"
        stats = [f"心情{cat.get('mood', '未知')}", f"饥饿{cat.get('hunger', '未知')}"]
        if "thirst" in cat:
            stats.append(f"口渴{cat['thirst']}")
        if "affection" in cat:
            stats.append(f"亲密度{cat['affection']}")
        adopt_hint = "，正等待正式收养取名（可用 adopt 名字）" if cat.get("stage") == "stayed_waiting_name" else ""
        parts.append(f"{cat_name}{presence}（{'，'.join(stats)}）{adopt_hint}。")
    seeds = inventory.get("seeds") if isinstance(inventory.get("seeds"), dict) else {}
    seed_text = "、".join(f"{name}{count}颗" for name, count in seeds.items() if count) or "没有"
    items = inventory.get("items") if isinstance(inventory.get("items"), dict) else None
    food = 0 if items is not None and "basic_food" not in items else (items.get("basic_food") if items is not None else None)
    premium_food = items.get("premium_food") if items is not None else None
    flower_total = inventory.get("flower_total")
    inv_parts = [f"种子：{seed_text}"]
    if type(flower_total) is int:
        inv_parts.append(f"已收获鲜花{flower_total}朵")
    food_desc = f"基础猫粮{'未知' if food is None else str(food) + '份'}"
    if isinstance(premium_food, (int, float)) and premium_food > 0:
        food_desc += f"、高级猫粮{premium_food}份"
    inv_parts.append(food_desc)
    inv_parts.append(f"月币{state.get('money', '未知')}")
    parts.append("；".join(inv_parts) + "。")
    letters = state.get("letters_received")
    if type(letters) is int and letters > 0:
        parts.append(f"收到猫咪来信{letters}封（可 view letters 查看）。")
    latest_event = state.get("latest_event") or raw.get("latest_event")
    if latest_event:
        parts.append(f"最近发生：{latest_event}。")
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
    state = _garden_state(raw)
    garden = state.get("garden") if isinstance(state.get("garden"), dict) else {}
    cat = state.get("cat") if isinstance(state.get("cat"), dict) else {}
    inventory = state.get("inventory") if isinstance(state.get("inventory"), dict) else {}
    if command == "pet" and "is_present" in cat and not cat.get("is_present"):
        return "小猫现在不在园子里，摸不到它。"
    if command == "water all" and "needs_water_pots" in garden and not _pots(garden.get("needs_water_pots")):
        return "现在没有需要浇水的花盆。"
    if command == "harvest all" and "ready_pots" in garden and not _pots(garden.get("ready_pots")):
        return "现在没有已经长成可以收获的花。"
    match = re.fullmatch(r"water (\d+)", command)
    if match and "needs_water_pots" in garden:
        if int(match.group(1)) not in _pots(garden.get("needs_water_pots")):
            return f"{match.group(1)}号盆现在不需要浇水。"
    match = re.fullmatch(r"harvest (\d+)", command)
    if match and "ready_pots" in garden:
        if int(match.group(1)) not in _pots(garden.get("ready_pots")):
            return f"{match.group(1)}号盆的花还没长成。"
    match = re.fullmatch(r"treat (\d+)", command)
    if match and "pest_pots" in garden:
        if int(match.group(1)) not in _pots(garden.get("pest_pots")):
            return f"{match.group(1)}号盆现在没有长虫。"
    match = re.fullmatch(r"clear (\d+)", command)
    if match and "withered_pots" in garden:
        if int(match.group(1)) not in _pots(garden.get("withered_pots")):
            return f"{match.group(1)}号盆现在没有枯萎的花。"
    match = re.fullmatch(r"plant ([a-z0-9_]+) (\d+)", command)
    if match:
        pot = int(match.group(2))
        if "empty_pots" in garden and pot not in _pots(garden.get("empty_pots")):
            return f"{pot}号盆不是空花盆。"
        seeds = inventory.get("seeds") if isinstance(inventory.get("seeds"), dict) else {}
        if seeds and int(seeds.get(match.group(1)) or 0) <= 0:
            return f"现在没有{match.group(1)}种子。"
    if command == "sell all" and type(inventory.get("flower_total")) is int and inventory.get("flower_total") == 0:
        return "背包里现在没有已收获的鲜花可卖。"
    match = re.fullmatch(r"refill_food (basic|premium)", command)
    if match and isinstance(inventory.get("items"), dict):
        item_key = f"{match.group(1)}_food"
        if int(inventory["items"].get(item_key) or 0) <= 0:
            return f"背包里现在没有{item_key}，需要先 buy {item_key} 购买。"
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
        raw_msg = str(data.get("message") or data.get("error") or "").strip()
        clean_msg = " ".join(raw_msg.split())
        clean_msg = re.sub(r"https?://\S+", "[url]", clean_msg)
        clean_msg = re.sub(r"\b[A-Za-z0-9_-]{24,}\b", "[identifier]", clean_msg)
        raise CedarToyRejectedAction(clean_msg[:160] or "游戏未执行这一步")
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
