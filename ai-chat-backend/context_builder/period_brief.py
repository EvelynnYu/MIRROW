"""Private-chat calendar facts, selected from the current utterance and its adjacent turn."""
import logging
import re
import sqlite3

from calendar_manager.period_records import get_period_summary


_TOPIC = re.compile(
    r"月经|例假|生理期|经期|痛经|来(?:大)?姨妈(?!家|那儿)|"
    r"(?:大)?姨妈(?:还?没来|来不来|什么时候来|晚了|推迟|周期|量|第[几一二三四五六七八九\d]天)|"
    r"^(?:大)?姨妈[？?。！!]*$"
)
_FOLLOW_UP = re.compile(
    r"(?:那|所以|我|我的|这次|上次|一般|通常|大概|你记得|是)*"
    r"(?:上次(?:来)?(?:是什么时候|什么时候来?的?|哪天来?的?)|"
    r"(?:来)?是?什么时候(?:来)?的?|哪天来的|"
    r"(?:平均|一般|通常)?(?:会)?(?:持续|来)?(?:几|多少)天|怎么还没来|还没来)"
    r"(?:呢|啊|呀|吗|来着|左右)*[？?。！!]*"
)


def _last_turn_mentions_period(history):
    for message in reversed(history or ()):
        meta = message if isinstance(message, dict) else message.metadata
        if meta.get("role") not in ("assistant", "user") or any(
            meta.get(key) for key in ("is_reminder", "is_sentinel", "is_wander", "event_type",
                                      "provider_internal", "notification_projection")
        ):
            continue
        content = message.get("content") if isinstance(message, dict) else message.content
        if isinstance(content, str) and _TOPIC.search(content):
            return True
        if meta["role"] == "user":
            break
    return False


def period_chat_brief(text, history=()):
    text = (text or "").strip()
    if not _TOPIC.search(text) and not (
        _FOLLOW_UP.fullmatch(text) and _last_turn_mentions_period(history)
    ):
        return ""
    try:
        summary = get_period_summary()
    except sqlite3.Error:
        logging.getLogger(__name__).warning("经期日历暂不可读", exc_info=True)
        return "经期日历本轮未能读取。"
    latest = next((p for p in summary["periods"] if p["start"] <= summary["today"]), None)
    if not latest:
        return "经期日历：截至今天没有已标记的经期记录。"
    text = f"经期日历：最近一次标记开始于 {latest['start']}，"
    if latest["ongoing"]:
        text += "今天仍有标记。"
    else:
        text += f"最后一个连续标记日为 {latest['end']}。"
    count = summary["sample_count"]
    if count >= 2:
        return text + f"已过去的 {count} 段记录平均每次标记 {summary['average_days']:g} 天。"
    if count == 1:
        return text + f"已过去的一段记录共标记 {summary['single_days']} 天。"
    return text + "尚无已过去的记录可计算平均持续天数。"
