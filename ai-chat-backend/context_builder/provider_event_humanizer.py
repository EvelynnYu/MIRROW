"""Provider-only (for_provider=True / render_history) event card humanizer.

Turns machine timestamps, internal UUID/hex IDs, English status codes,
raw JSON dumps, inverted pronouns, and repetitive manual boilerplate into
concise, first/second-person Chinese suitable for AI's conversation context.
Stored rows in ``event_chronicle.db``, ``for_provider=False``, and Memory V2
sources are never mutated by this module.
"""

from __future__ import annotations

from datetime import datetime
import json
import re
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from material_time import local_source_clock
from time_utils import TIMEZONE

_TZ = ZoneInfo(TIMEZONE)

_ISO_TS_RE = re.compile(
    r"\b(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?)\b"
)
_EPOCH_RE = re.compile(r"^\d{9,13}(?:\.\d+)?$")

_WORKSHOP_STATUS_LABELS: tuple[tuple[str, str], ...] = (
    ("recovery_required", "待恢复"),
    ("accepted_work", "已验收待决定"),
    ("budget_paused", "已暂停（额度）"),
    ("confirmed", "已确认方案"),
    ("published", "已分享"),
    ("accepted", "已验收"),
    ("archived", "已归档"),
    ("canceled", "已取消"),
    ("paused", "已暂停"),
    ("failed", "未成功"),
    ("ready", "已制作完成待验收"),
    ("plan", "拟定方案中"),
)
_WORKSHOP_STATUS_RE = re.compile(
    r"(?<![A-Za-z0-9_])("
    + "|".join(re.escape(k) for k, _ in _WORKSHOP_STATUS_LABELS)
    + r")(?![A-Za-z0-9_])"
)
_WORKSHOP_STATUS_MAP = dict(_WORKSHOP_STATUS_LABELS)

_THIRD_PERSON_K_ACTION_RE = re.compile(
    r"(?<![A-Za-z0-9_])K\s*(?=(?:"
    r"又许了|新许了|许了|回复了|实现|完成|删除|发了一条|发了|给|评论了|点赞|"
    r"分享作品|分享了|查看|查询|检索|打开|关闭|创建|更新|发送|安排|调整|保存|记录|设置|生成|"
    r"听到|读完了|参加的|投给|出局|获胜|最终选择"
    r"))"
)


def format_local_clock(raw: Any, *, seconds: bool = False) -> str:
    """Format an ISO string or Unix timestamp into local YYYY-MM-DD HH:MM[:SS]."""
    text = str(raw or "").strip()
    if not text:
        return ""
    if _EPOCH_RE.match(text):
        try:
            dt = datetime.fromtimestamp(float(text), tz=_TZ)
            return dt.strftime("%Y-%m-%d %H:%M:%S" if seconds else "%Y-%m-%d %H:%M")
        except (OSError, OverflowError, ValueError):
            return ""
    return local_source_clock(text, seconds=seconds)


def replace_iso_clocks(text: str, *, seconds: bool = False) -> str:
    """Compact ISO-8601 timestamps inside text to readable local clocks."""
    if not text or "T" not in text:
        return text

    def _sub(match: re.Match[str]) -> str:
        formatted = format_local_clock(match.group(1), seconds=seconds)
        return formatted or match.group(1)

    return _ISO_TS_RE.sub(_sub, text)


def _collapse_punctuation(text: str) -> str:
    text = re.sub(r"。；", "；", text)
    return re.sub(r"。。+", "。", text)


def _dedupe_adjacent_semicolon_clauses(text: str) -> str:
    """Drop verbatim consecutive duplicate clauses inside one summary line."""
    lines = text.splitlines()
    changed = False
    for idx, line in enumerate(lines):
        if "；" not in line:
            continue
        trailing = "。" if line.endswith("。") else ""
        body = line[:-1] if trailing else line
        prefix = ""
        m_prefix = re.match(r"^(你当时的(?:虚构游戏)?漫想：)(.+)$", body)
        if m_prefix:
            prefix, body = m_prefix.group(1), m_prefix.group(2)
        parts = [part.strip() for part in body.split("；") if part.strip()]
        if len(parts) < 2:
            continue
        deduped: list[str] = []
        for part in parts:
            if deduped and part == deduped[-1]:
                changed = True
                continue
            deduped.append(part)
        if changed:
            lines[idx] = f"{prefix}{'；'.join(deduped)}{trailing}"
    return "\n".join(lines) if changed else text


def clean_wander_projection_text(text: str) -> str:
    """Humanize wander activity cards and compact inline technical markers."""
    cleaned = str(text or "")
    if not cleaned:
        return ""
    cleaned = re.sub(r"(?<=[\u4e00-\u9fff])\s+K\s*的手机", "你的手机", cleaned)
    cleaned = re.sub(r"(?<![A-Za-z0-9_])K\s+(?=(?!的)[\u4e00-\u9fff])", "你", cleaned)
    cleaned = re.sub(r"(?<![A-Za-z0-9_])K\s*的手机", "你的手机", cleaned)
    cleaned = re.sub(
        r"[。.]?\s*书柜索引：source=[^；。\n]+(?:，event_id=[^；。\n]+)?([；。]?)",
        lambda m: "（已收入书柜）" + (m.group(1) or "。"),
        cleaned,
    )
    cleaned = re.sub(
        r"(你当时的漫想：)\s*用户追踪\s*·\s*",
        r"\1查看人类伙伴状态 · ",
        cleaned,
    )
    cleaned = re.sub(
        r"活动状态：aborted(?=[；。\n]|$)",
        "活动状态：已中止",
        cleaned,
    )
    cleaned = re.sub(
        r"活动状态：succeeded(?=[；。\n]|$)",
        "活动状态：已完成",
        cleaned,
    )
    cleaned = re.sub(
        r"活动状态：failed(?=[；。\n]|$)",
        "活动状态：未成功",
        cleaned,
    )
    cleaned = re.sub(
        r"执行：running(?=\s+\d+|[；。\n]|$)",
        "执行：执行中",
        cleaned,
    )
    cleaned = _collapse_punctuation(cleaned)
    cleaned = _dedupe_adjacent_semicolon_clauses(cleaned)
    return cleaned


def compact_workshop_event_text(text: str) -> str:
    """Translate English workshop status tokens and drop repetitive static manual definitions."""
    raw = str(text or "")
    if not raw or not raw.startswith("[工作坊记录]"):
        return raw

    cleaned = raw
    cleaned = cleaned.replace("「AI 的保密工单」", "「你的保密工单」")
    cleaned = cleaned.replace("「AI 的工作坊来访」", "「你的工作坊来访」")
    cleaned = re.sub(r"(?<![A-Za-z0-9_])AI\s+(?=分享了|完成了|验收了|打开了)", "你", cleaned)
    cleaned = _WORKSHOP_STATUS_RE.sub(
        lambda m: _WORKSHOP_STATUS_MAP.get(m.group(1), m.group(1)),
        cleaned,
    )

    # Remove repetitive static manual text, internal UI routes, and raw cabinet telemetry.
    cleaned = re.sub(r"\s*AI来访时收到的工单状态定义：[^。\n]+。?", "", cleaned)
    cleaned = re.sub(r"\s*AI本次计划选择的工作坊入口：[a-zA-Z0-9_]+；计划目的与实际动作另列。?", "", cleaned)
    cleaned = re.sub(r"\s*本次收到的当前未归档工单数量：\d+。?", "", cleaned)
    cleaned = re.sub(r"\s*AI来访时收到作品柜的参观记录：[^。\n]+。?", "", cleaned)
    cleaned = re.sub(r"\s*AI来访时收到作品柜历史工单数量：\d+[^。\n]*[。…]?", "", cleaned)
    cleaned = re.sub(
        r"\s*AI来访时收到的已完成、尚未分享保密收藏数量：\d+；其中尚未选择分享或收藏：0。明确收藏的作品不属于待办。?",
        "",
        cleaned,
    )
    cleaned = re.sub(
        r"\s*AI来访时收到的已完成、尚未分享保密收藏数量：(\d+)；(?:这是收藏统计，不是待办。?|其中尚未选择分享或收藏：(\d+)。明确收藏的作品不属于待办。?)",
        lambda m: (
            f" 尚有 {m.group(2)} 份已验收作品待决定分享或收藏。"
            if m.group(2) and int(m.group(2)) > 0
            else ""
        ),
        cleaned,
    )
    cleaned = re.sub(
        r"\s*AI来访时收到的当前工作坊概况：当前有(\d+)张未完成工单、(\d+)份已验收保密作品待选择分享或收藏，共\d+项待(?:AI|你)决定。?",
        lambda m: (
            "\n当时工作坊还有 "
            + "、".join(
                p for p in (
                    f"{m.group(1)} 张未完成工单" if int(m.group(1)) > 0 else "",
                    f"{m.group(2)} 份已验收作品待决定" if int(m.group(2)) > 0 else "",
                ) if p
            )
            + "。"
            if int(m.group(1)) > 0 or int(m.group(2)) > 0
            else ""
        ),
        cleaned,
    )
    cleaned = re.sub(
        r"\s*AI来访时收到的当前工作坊概况：工作坊空闲：没有未完成工单或待处理决定。?",
        "",
        cleaned,
    )
    cleaned = re.sub(
        r"\s*AI本次收到的作品目录：《([^》]+)》[^。\n]*[。…]?",
        r"\n看过作品目录：《\1》（未打开）。",
        cleaned,
    )
    cleaned = re.sub(r"\s*AI本次提交的工作坊动作：finish；需求版本\d+。?", "", cleaned)
    cleaned = re.sub(r"；现在可查看讨论、作品并补充灵感。?", "。", cleaned)
    cleaned = re.sub(r"；?实际动作按原记录保留。?", "", cleaned)
    cleaned = re.sub(r"。?浏览记录不代表验收或喜欢。?", "", cleaned)
    cleaned = re.sub(r"；?工单与现场保留。?", "", cleaned)
    cleaned = re.sub(r"；原方案保留在历史，新一轮方案由\s*(?:AI|你)\s*确认。?", "。", cleaned)
    cleaned = re.sub(r"，原验收作品保留，新方案仍由\s*(?:AI|你)\s*确认。?", "。", cleaned)
    cleaned = re.sub(r"；(?:空闲后|条件恢复后)自动续跑(?:，不追加额度)?。?", "。", cleaned)
    cleaned = cleaned.replace("「你的工作坊来访」· 来访结束：这次工作坊来访已结束", "工作坊来访结束")
    cleaned = (
        cleaned.replace("AI 来访结束", "来访结束")
        .replace("待AI决定", "待你决定")
    )
    cleaned = re.sub(r"([：:])\s*。", "。", cleaned)
    cleaned = re.sub(r"。{2,}", "。", cleaned)
    cleaned = replace_iso_clocks(cleaned)
    cleaned = re.sub(r"\n{2,}", "\n", cleaned).strip()
    return cleaned


def _compact_checkup_text(text: str) -> str:
    cleaned = str(text or "")
    if cleaned.startswith("[查岗事实] AI进行了一次查岗"):
        cleaned = cleaned.replace("[查岗事实] AI进行了一次查岗", "[查岗事实] 你进行了一次查岗", 1)
    cleaned = re.sub(
        r"正在查询人类伙伴的全部健康数据\.\.\.[：:]\s*已取得；?(?:来源回执[：:]\s*)?(?:健康数据汇总[：:]\s*)?",
        "健康数据：",
        cleaned,
    )
    cleaned = re.sub(r"正在查询[^：:\n]{0,24}\.\.\.[：:]\s*", "", cleaned)
    cleaned = cleaned.replace("（不是手机步数；可能未覆盖全天）", "")
    cleaned = re.sub(r"；?原生分期提示未经厂商算法校[^；。\n]*", "", cleaned)
    if "昨晚睡眠约" in cleaned:
        cleaned = re.sub(
            r"结束日期归属\d{4}-\d{2}-\d{2}的设备睡眠分钟累计\d+分钟；?(?:这是历史记录，不等于当前入睡状态，也不同于人类伙伴声明睡眠)?\s*",
            "",
            cleaned,
        )
    else:
        cleaned = cleaned.replace("这是历史记录，不等于当前入睡状态，也不同于人类伙伴声明睡眠", "（历史记录）")
    cleaned = re.sub(r"❤️\s*心率:\s*暂无数据(?:\s*小米手环\d*（手机蓝牙同步）)?[；;]?", "心率：暂无最新数据；", cleaned)
    cleaned = re.sub(r"（测于\s*\d{4}-\d{2}-\d{2}\s+(\d{2}:\d{2}):\d{2}，北京时间）", r"（\1）", cleaned)
    cleaned = re.sub(r"（记录于\s*(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}):\d{2}（北京时间））", r"（\1）", cleaned)
    cleaned = re.sub(r"手机活动与使用记录：已取得；(?:来源回执：)?(?:📱\s*\*\*人类伙伴手机状态\*\*\s*)?", "手机状态：", cleaned)
    cleaned = re.sub(r"\*\*([^*]+)\*\*", r"\1", cleaned)
    cleaned = re.sub(r"\|\s*\?\s*屏幕时间", "| 屏幕时间", cleaned)
    cleaned = re.sub(r"：\s*：", "：", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    if len(cleaned) > 360:
        cleaned = cleaned[:340].rstrip() + "…（完整逐来源回执见查岗记录）"
    return cleaned


def _compact_model_switch_text(text: str) -> str:
    m = re.match(r"^【运行事件｜([^；\n]+)；不是用户发言】\n?([\s\S]*)$", text)
    if m:
        clock = format_local_clock(m.group(1), seconds=False) or m.group(1)
        body = m.group(2).strip()
        body = body.replace("从 未知 切换为 ", "切换为 ")
        body = body.replace(
            "。后台任务仍使用各自配置，已开始的调用保留其原模型。",
            "（后台任务沿用各自配置）。",
        )
        return f"[运行事件｜{clock}｜非用户发言] {body}"
    return replace_iso_clocks(text)


def _compact_ui_workshop_invite(text: str) -> str:
    if not text.startswith("[界面快捷邀请] 事件时间="):
        return replace_iso_clocks(text)
    m_time = re.search(r"事件时间=([^；\n]+)；", text)
    clock = format_local_clock(m_time.group(1), seconds=False) if m_time else ""
    prefix = f"[界面邀请｜{clock}]" if clock else "[界面邀请]"
    note = ""
    m_note = re.search(
        r"也看看已有工单和作品。\n([\s\S]*?)；这是界面生成的操作",
        text,
    )
    if m_note:
        note = m_note.group(1).strip()
    note_part = f"（附言：{note}）" if note else ""
    return f"{prefix} 人类伙伴点按钮邀你去工作坊看看{note_part}。"


def _compact_xhs_forward_text(text: str) -> str:
    cleaned = re.sub(r"^🍠\s*", "[小红书转发] ", text.strip())
    if not cleaned.startswith("[小红书转发]"):
        cleaned = f"[小红书转发] {cleaned}"
    cleaned = re.sub(r"(?<![A-Za-z0-9_])AI\s*已把", "你已把", cleaned)
    return cleaned.replace("转发到你的小红书私信", "转发到人类伙伴的小红书私信")


def _compact_tool_event_text(text: str) -> str:
    cleaned = re.sub(
        r"你执行操作(?:（[^）]*）)?：结果未确认，(?:K\s*)?([^。\n]+)。",
        r"你尝试「\1」（结果未确认）。",
        text,
    )
    return _THIRD_PERSON_K_ACTION_RE.sub("你", cleaned)


def _compact_reminder_text(text: str) -> str:
    cleaned = re.sub(
        r"^\[提醒事件记录；决定说明属于 AI 当时的判断，设备操作以回执为准\]\s*⏰?\s*",
        "[提醒记录] ",
        text,
    )
    cleaned = re.sub(r"(?<![A-Za-z0-9_])K\s+按掉了", "你按掉了", cleaned)
    cleaned = cleaned.replace("\n当时的想法：", "\n你当时的想法：")
    return cleaned.replace(" 当时的想法：", "\n你当时的想法：")


def _compact_ambient_text(text: str) -> str:
    cleaned = text.replace("[环境观察事件] AI听到一段环境声音：", "[环境声音感知] 你听到一段环境声音：", 1)
    cleaned = re.sub(r"(?<![A-Za-z0-9_])K(?=(?:听到|于|可以))", "你", cleaned)
    cleaned = cleaned.replace("说话人无法确认。。说话人未确认。", "说话人未确认。")
    return _collapse_punctuation(cleaned)


def _compact_social_gift_text(text: str) -> str:
    m = re.match(r"^\[共域赠礼事实\]\s*收据时间[：:]([^。\n]+)。([\s\S]*)$", text)
    if m:
        clock = format_local_clock(m.group(1), seconds=False) or m.group(1).strip()
        body = m.group(2).strip()
        body = body.replace("K留言：", "你的留言：")
        return _collapse_punctuation(f"[共域赠礼｜{clock}] {body}")
    return _collapse_punctuation(text.replace("K留言：", "你的留言："))


def humanize_provider_events(
    projected: list[dict[str, Any]], originals: Mapping[str, dict[str, Any]]
) -> None:
    """Apply provider-only readability and cross-card dedup without mutating stored DB rows."""
    seen_incoming_post_ids: set[str] = set()
    seen_incoming_quotes: list[str] = []

    for item in projected:
        mid = str(item.get("message_id") or "")
        orig = originals.get(mid, item)
        etype = str(item.get("event_type") or "")
        text = str(item.get("content") or "")

        if etype == "wander_activity":
            item["content"] = clean_wander_projection_text(text)
            continue

        if etype == "checkup_observation":
            item["content"] = _compact_checkup_text(text)
            continue

        if etype == "workshop_event":
            item["content"] = compact_workshop_event_text(text)
            continue

        if etype == "model_switch":
            item["content"] = _compact_model_switch_text(text)
            continue

        if etype == "ui_action:visit_workshop":
            item["content"] = _compact_ui_workshop_invite(text)
            continue

        if etype == "xhs_forward":
            item["content"] = _compact_xhs_forward_text(text)
            continue

        if etype == "band_action":
            item["content"] = _THIRD_PERSON_K_ACTION_RE.sub("你", text)
            continue

        if etype == "music_library_event":
            cleaned = text.replace("[事件记录] AI已确认把", "[歌单记录] 你已把")
            cleaned = re.sub(r"^\[事件记录\]\s*AI\s*", "[歌单记录] 你", cleaned)
            item["content"] = cleaned
            continue

        if etype == "social_gift":
            item["content"] = _compact_social_gift_text(text)
            continue

        if etype == "ambient_listening_observation":
            item["content"] = _compact_ambient_text(text)
            continue

        if etype in {"reminder_decision", "reminder_alarm"}:
            item["content"] = _compact_reminder_text(text)
            continue

        if etype in {"wish_board_update", "social_feed_update"}:
            item["content"] = _THIRD_PERSON_K_ACTION_RE.sub("你", text)
            continue

        if etype == "tool_event":
            item["content"] = _compact_tool_event_text(text)
            continue


_WANDER_TELEMETRY_LINE_RE = re.compile(
    r"^(?:"
    r"当时活动状态：完成[。]?|"
    r"当时执行：[^。\n]+。|"
    r"完成回执：[^。\n]+。|"
    r"该曲执行=[^\n]+|"
    r"曲长秒=[^\n]+|"
    r"开始=\d{4}-\d{2}-\d{2}[^\n]+|"
    r"played=[^\n]+|"
    r"playback_requested=[^\n]+"
    r")$"
)


def _normalize_wander_memory_labels(text: str) -> str:
    cleaned = text
    for before, after in (
        ("AI 当时对本轮的判断（主观原述）：", "当时判断："),
        ("AI 当时留下的感受（原话）：", "当时感受："),
        ("AI 当时的回顾（原话）：", "当时回顾："),
        ("AI当时的感想（AI原述）：", "当时感想："),
        ("你当时留下的感想（原话）：", "当时感想："),
        ("你当时的回顾（原话）：", "当时回顾："),
        ("AI 的漫想事件：", "你当时的漫想："),
        ("AI 的虚构游戏漫想事件：", "你当时的虚构游戏漫想："),
        ("AI的活动材料：", "你当时的活动："),
        ("AI 翻看了", "你翻看了"),
        ("AI 细读了", "你细读了"),
        ("AI 写下", "你写下"),
    ):
        cleaned = cleaned.replace(before, after)
    return cleaned


def humanize_recent_inner_wander_text(text: str) -> str:
    """Clean machine execution telemetry and third-person labels inside recent_inner_wander."""
    raw = str(text or "")
    if not raw:
        return ""
    kept: list[str] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if _WANDER_TELEMETRY_LINE_RE.match(stripped):
            continue
        if stripped.startswith(("手机任务：", "游戏进度：")) and "{" in stripped:
            continue
        stripped = _normalize_wander_memory_labels(stripped)
        stripped = clean_wander_projection_text(stripped)
        stripped = replace_iso_clocks(stripped)
        kept.append(stripped)
    if not kept:
        return "已完成。"
    return "\n  ".join(kept)


def humanize_yesterday_text(text: str) -> str:
    """Apply provider-only readability to event/wander lines inside yesterday context without touching chat prose."""
    raw = str(text or "")
    if not raw:
        return ""
    out_lines: list[str] = []
    for line in raw.splitlines():
        m_prefix = re.match(r"^(\[\d[^\]]*\])\s*(.*)$", line)
        if m_prefix:
            tag, body = m_prefix.group(1), m_prefix.group(2)
            # Normal chat turns stay verbatim.
            if re.match(r"^(?:人类伙伴说|K(?:[🛡️💭⏰]|（语音[^）]*）)?[：:])", body):
                out_lines.append(line)
                continue
            inner_tag = tag[1:-1]
            compact_clock = format_local_clock(inner_tag, seconds=False)
            if compact_clock:
                tag = f"[{compact_clock[5:]}]"
            body = _normalize_wander_memory_labels(body)
            if body.startswith("[工作坊记录]"):
                body = compact_workshop_event_text(body)
            elif body.startswith("[查岗事实]"):
                body = _compact_checkup_text(body)
            else:
                body = clean_wander_projection_text(body)
                body = replace_iso_clocks(body)
            out_lines.append(f"{tag} {body}" if body else tag)
        else:
            if line.startswith("[工作坊记录]"):
                out_lines.append(compact_workshop_event_text(line))
            else:
                cleaned = _normalize_wander_memory_labels(line)
                cleaned = clean_wander_projection_text(cleaned)
                out_lines.append(replace_iso_clocks(cleaned))
    return "\n".join(out_lines)
