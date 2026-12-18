"""Player-visible, read-only chapter view over durable game nodes."""

from __future__ import annotations

from typing import Any

from .cedartoy_client import GAMES
from .cedartoy_sim_games import GUIDES
from .game_handler import _moonlit_state


def _text(value: Any, limit: int = 8000) -> str:
    return value[:limit] if isinstance(value, str) else ""


def _chapter(payload: dict[str, Any]) -> tuple[str, str]:
    game = payload.get("game")
    if game in GUIDES:
        return game, GAMES[game] + "记录"
    if game in {"mbti", "sins_virtues"}:
        return "test", "测试题目与结果"
    if game == "fishing":
        return "fishing", "钓鱼记录"
    for source in ("before", "outcome", "checkpoint"):
        state = payload.get(source) or {}
        if not isinstance(state, dict):
            continue
        chapter = state.get("chapter")
        if isinstance(chapter, dict):
            number = chapter.get("number")
            title = _text(chapter.get("title"), 120)
            protagonist = _text(chapter.get("protagonist"), 80)
            if number is not None or title:
                key = f"{number}:{title}"
                label = " · ".join(part for part in (
                    f"第 {number} 章" if number is not None else "",
                    title, protagonist,
                ) if part)
                return key, label
    if game == "moonlit":
        checkpoint = payload.get("checkpoint") or {}
        state = _moonlit_state(checkpoint) if isinstance(checkpoint, dict) else {}
        phase = _text(state.get("phase"), 80)
        if phase:
            return f"phase:{phase}", phase
    return "unknown", "游玩记录"


def _options(payload: dict[str, Any]) -> list[dict[str, str]]:
    before = payload.get("before") or {}
    if not isinstance(before, dict):
        return []
    choices = before.get("choices") or before.get("options")
    if not isinstance(choices, list) and payload.get("game") == "moonlit":
        choices = _moonlit_state(before).get("actions")
    if not isinstance(choices, list):
        return []
    result = []
    for item in choices[:80]:
        if isinstance(item, dict):
            label = _text(item.get("label") or item.get("name") or item.get("command"), 160)
            description = _text(item.get("text") or item.get("description"), 3000)
        elif isinstance(item, str):
            label, description = _text(item, 160), ""
        else:
            continue
        if label or description:
            result.append({"label": label, "text": description})
    return result


_SECTION_LABELS = {'garden': '花园', 'cat': '猫咪', 'inventory': '库存', 'shop': '商店',
                   'collectibles': '收藏', 'encyclopedia': '图鉴', 'journal': '日记',
                   'letters': '信件', 'bouquets': '花束', 'cottage': '小屋'}


def _command_label(game: str, params: dict[str, Any], action: str) -> str:
    """Translate CedarToy's sim-game commands; unknown commands stay verbatim."""
    import re as _re
    if action == "view":
        section = _text(params.get("section"), 40)
        return "查看" + _SECTION_LABELS.get(section, section or "花园")
    command = _text(params.get("command"), 80)
    if not command:
        return ""
    if game == "garden_cat":
        if command == "pet":
            return "摸了摸猫"
        if command == "sell all":
            return "卖掉所有花"
        match = _re.fullmatch(r"refill_food (basic|premium)", command)
        if match:
            return "补充" + ("基础猫粮" if match.group(1) == "basic" else "高级猫粮")
        match = _re.fullmatch(r"(water|treat|harvest) (\d+)", command)
        if match:
            verb = {"water": "浇水", "treat": "照料", "harvest": "收获"}[match.group(1)]
            return f"{verb}{match.group(2)}号盆"
        match = _re.fullmatch(r"plant ([a-z0-9_]+) (\d+)", command)
        if match:
            seed = {'daisy': '雏菊', 'rose': '玫瑰', 'tulip': '郁金香', 'sunflower': '向日葵',
                    'lavender': '薰衣草', 'lily': '百合'}.get(match.group(1), match.group(1))
            return f"在{match.group(2)}号盆种下{seed}"
        match = _re.fullmatch(r"buy ([a-z0-9_]+) (\d+)", command)
        if match:
            return f"买{match.group(2)}份{match.group(1)}"
    if game == "delve":
        fixed = {"handshake defaults": "确认开局", "dig": "下镐挖掘", "return": "回营",
                 "sell common": "出售普通藏品", "museum": "查看图鉴",
                 "map": "查看地图", "journal": "查看手帐"}
        if command in fixed:
            return fixed[command]
        match = _re.fullmatch(r"choose ([ABC])", command)
        if match:
            return "选择 " + match.group(1)
        match = _re.fullmatch(r"upgrade (\w+)", command)
        if match:
            return "升级" + {"pickaxe": "镐", "lantern": "灯", "rope": "绳", "backpack": "背包"}.get(match.group(1), "装备")
    if game == "burger":
        fixed = {"orders": "看订单", "accept": "接单", "wait": "等待火候", "check": "检查",
                 "serve": "出餐", "auto order 1": "自动经营一单"}
        if command in fixed:
            return fixed[command]
        match = _re.fullmatch(r"grill (beef|chicken|egg|bacon)", command)
        if match:
            return "烤" + {"beef": "牛肉", "chicken": "鸡肉", "egg": "鸡蛋", "bacon": "培根"}[match.group(1)]
        if command.startswith("build "):
            return "组装汉堡"
        if command.startswith("sauce "):
            return "加酱"
        match = _re.fullmatch(r"(flip|take) (\d+)", command)
        if match:
            return ("翻转编号" if match.group(1) == "flip" else "取出编号") + match.group(2)
    if game == "fishing":
        fixed = {"cast": "抛一竿", "shop": "看渔具店", "goto": "看钓点", "dive": "下潜",
                 "surface": "上浮", "status": "查看状态", "help": "查看帮助",
                 "encyclopedia": "看图鉴", "sell all": "卖掉所有鱼"}
        if command in fixed:
            return fixed[command]
        match = _re.fullmatch(r"cast (\d+)(?: stop=\S+)?", command)
        if match:
            return f"连续抛{match.group(1)}竿"
        match = _re.fullmatch(r"(buy|choose) ([A-Za-z0-9_-]+)(?: (\d+))?", command)
        if match:
            return ("买" if match.group(1) == "buy" else "选择 " + match.group(2))
        match = _re.fullmatch(r"sell (species|item) ([A-Za-z0-9_-]+)", command)
        if match:
            return "出售" + ("鱼类 " if match.group(1) == "species" else "物品 ") + match.group(2)
        match = _re.fullmatch(r"goto ([A-Za-z0-9_-]+)", command)
        if match:
            return "去钓点 " + match.group(1)
    return command


def _step(row: dict[str, Any], index: int) -> dict[str, Any]:
    payload = row.get("source_payload") or {}
    if not isinstance(payload, dict):
        payload = {}
    before = payload.get("before") or {}
    after = payload.get("outcome") or {}
    params = payload.get("action_params") or {}
    before = before if isinstance(before, dict) else {}
    after = after if isinstance(after, dict) else {}
    params = params if isinstance(params, dict) else {}
    action = _text(payload.get("action"), 80)
    game = _text(payload.get("game"), 40)
    choice = _text(params.get("label"), 300)
    if not choice and game in {"garden_cat", "delve", "burger", "fishing"}:
        choice = _command_label(game, params, action)
    if not choice:
        choice = _text(params.get("command") or params.get("section"), 300)
    # Answer batches keep only their count; the full score array stays in the
    # node record instead of becoming a step title.
    answers = params.get("a_scores") or params.get("answers")
    if isinstance(answers, list):
        choice = ""
    if not choice:
        choice = {"continue_scene": "继续阅读", "start_next_chapter": "进入下一章",
                  "save_chapter_reflection": "保存章节感想", "create_save": "创建新存档",
                  "new": "开启新局", "mbti_start": "开始16题人格测试",
                  "sins_virtues_start": "开始35题七宗罪七美德测试",
                  "mbti_answer_batch": "提交了16题作答",
                  "sins_virtues_answer_batch": "提交了35题作答",
                  "mbti_get_result": "查看人格测试结果",
                  "sins_virtues_get_result": "查看七宗罪七美德结果",
                  "status": "查看当前状态", "view": "查看花园",
                  "cmd": "推进了一步"}.get(action, action)
    from .game_results import human_text, result_facts, result_text
    scene = human_text(before.get("context") or before.get("text"))[:8000]
    outcome = human_text(after.get("context") or after.get("text"))[:8000]
    facts = result_facts([row])
    if facts:
        actual_result = ('\n'.join(' · '.join(part for part in (item.get('title'), item.get('narrative')) if part)
                                  for item in facts[0]['endings']) if facts[0].get('endings') else result_text(facts[0]))
        fact_body = human_text(facts[0].get('text'))
        already_shown = actual_result in outcome or (fact_body and fact_body in outcome)
        if not already_shown:
            outcome = (outcome + '\n' + actual_result).strip()
    ending = after.get("ending")
    if isinstance(ending, dict):
        ending = " · ".join(part for part in (
            _text(ending.get("title"), 200), _text(ending.get("narrative"), 4000)
        ) if part)
    if isinstance(ending, str) and ending and ending not in outcome:
        outcome = (outcome + "\n" + ending).strip()
    return {
        "node_id": str(row.get("node_id") or ""), "index": index,
        "at": str(row.get("completed_at") or row.get("started_at") or ""),
        "status": "completed" if row.get("execution_status") == "succeeded" else "unconfirmed",
        "action": action, "choice": choice, "reason": _text(payload.get("reason"), 1000),
        "scene": scene, "options": _options(payload),
        "outcome": outcome, "result_summary": human_text(str(row.get("source_summary") or ""))[:1000],
        "reflection": _text(row.get("reflection"), 2000),
    }


def project_chronicle(rows: list[dict[str, Any]], key: str) -> dict[str, Any] | None:
    matched = [row for row in rows if isinstance((row.get("source_payload") or {}), dict)
               and (row.get("source_payload") or {}).get("playthrough_key") == key]
    if not matched:
        return None
    first = matched[0]["source_payload"]
    if first.get("game") not in GAMES:
        return None
    chapters: list[dict[str, Any]] = []
    step_number = 0
    for row in rows:
        payload = row.get("source_payload") or {}
        if not isinstance(payload, dict):
            payload = {}
        if payload.get("playthrough_key") not in {None, key}:
            continue
        if row.get("execution_status") == "succeeded" and payload.get("playthrough_key") != key:
            continue
        if row.get("execution_status") != "succeeded" and not chapters:
            continue
        chapter_key, label = _chapter(payload) if payload else (
            chapters[-1]["key"], chapters[-1]["title"])
        if not chapters or chapters[-1]["key"] != chapter_key:
            chapters.append({"key": chapter_key, "title": label, "steps": []})
        step_number += 1
        chapters[-1]["steps"].append(_step(row, step_number))
    return {"playthrough_key": key, "game": first["game"], "slot": first.get("slot"),
            "chapters": chapters}


def read_chronicle(creator: Any, key: str) -> dict[str, Any] | None:
    runner = creator._ensure_runtime_runner()
    runner.initialize()
    successes = [row for row in runner.store.list_game_history()
                 if isinstance(row.get("source_payload"), dict)
                 and row["source_payload"].get("playthrough_key") == key]
    if not successes:
        return None
    activity_ids = {row["activity_id"] for row in successes}
    rows = [row for activity_id in activity_ids for row in runner.store.list_nodes(activity_id)]
    rows.sort(key=lambda row: (str(row.get("created_at") or ""), int(row.get("round_index") or 0)))
    return project_chronicle(rows, key)
