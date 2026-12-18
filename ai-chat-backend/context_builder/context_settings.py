"""Shared runtime settings for scene context scopes and social continuity.

All getters are read-only and fall back cleanly to defaults when settings are
unavailable or partially mocked in isolated tests.
"""
from __future__ import annotations

from typing import Any

SOCIAL_PRIVATE_HISTORY_MODES = frozenset({"hybrid", "recent", "full", "off"})
CHAT_WANDER_FOLD_HOURS_OPTIONS = frozenset({0, 1, 2, 4})
CHAT_LEDGER_SCOPES = frozenset({"recent_7d", "all", "off"})
WANDER_GAME_HISTORY_SCOPES = frozenset({"current_playthrough", "current_game", "all"})
WANDER_BOOKSHELF_PAGE_SIZES = {
    "compact": (40, 25),
    "standard": (80, 50),
    "full": (200, 100),
}

DEFAULTS = {
    "social_private_history_mode": "hybrid",
    "social_private_history_count": 12,
    "social_memory_recall_limit": 5,
    "chat_merge_duplicate_events": True,
    "chat_wander_fold_hours": 2,
    "chat_ledger_scope": "recent_7d",
    "chat_scp_top_k": 1,
    "wander_game_history_scope": "current_playthrough",
    "wander_bookshelf_page_size": "compact",
}


def _read_setting(key: str) -> Any:
    try:
        from settings_manager import get_setting

        value = get_setting(key)
    except Exception:
        return DEFAULTS.get(key)
    return DEFAULTS.get(key) if value is None else value


def get_social_private_history_config() -> tuple[str, int]:
    """Return ``(mode, count)`` for shared social extension history."""
    mode = _read_setting("social_private_history_mode")
    if not isinstance(mode, str) or mode not in SOCIAL_PRIVATE_HISTORY_MODES:
        mode = DEFAULTS["social_private_history_mode"]
    raw_count = _read_setting("social_private_history_count")
    if isinstance(raw_count, bool) or not isinstance(raw_count, int) or not 0 <= raw_count <= 30:
        count = DEFAULTS["social_private_history_count"]
    else:
        count = raw_count
    return mode, count


def get_social_memory_recall_limit() -> int:
    """Return shared Memory V2 recall limit ``0..8`` for social channels."""
    raw = _read_setting("social_memory_recall_limit")
    if isinstance(raw, bool) or not isinstance(raw, int) or not 0 <= raw <= 8:
        return DEFAULTS["social_memory_recall_limit"]
    return raw


def get_chat_event_config() -> tuple[bool, int]:
    """Return ``(merge_duplicate_events, wander_fold_hours)`` for main chat."""
    raw_merge = _read_setting("chat_merge_duplicate_events")
    merge = raw_merge if isinstance(raw_merge, bool) else DEFAULTS["chat_merge_duplicate_events"]
    raw_hours = _read_setting("chat_wander_fold_hours")
    if isinstance(raw_hours, bool) or not isinstance(raw_hours, int) or raw_hours not in CHAT_WANDER_FOLD_HOURS_OPTIONS:
        hours = DEFAULTS["chat_wander_fold_hours"]
    else:
        hours = raw_hours
    return merge, hours


def get_chat_ledger_scope() -> str:
    """Return main-chat pending-ledger injection scope."""
    raw = _read_setting("chat_ledger_scope")
    if isinstance(raw, str) and raw in CHAT_LEDGER_SCOPES:
        return raw
    return DEFAULTS["chat_ledger_scope"]


def get_chat_scp_top_k() -> int:
    """Return automatic SCP entry count ``0..2`` for main chat."""
    raw = _read_setting("chat_scp_top_k")
    if isinstance(raw, bool) or not isinstance(raw, int) or not 0 <= raw <= 2:
        return DEFAULTS["chat_scp_top_k"]
    return raw


def get_wander_game_history_scope() -> str:
    """Return history projection scope for Wander game turns."""
    raw = _read_setting("wander_game_history_scope")
    if isinstance(raw, str) and raw in WANDER_GAME_HISTORY_SCOPES:
        return raw
    return DEFAULTS["wander_game_history_scope"]


def get_wander_bookshelf_limits() -> tuple[int, int]:
    """Return ``(bookmark_limit, shelf_limit)`` for Wander bookshelf browsing."""
    raw = _read_setting("wander_bookshelf_page_size")
    key = raw if isinstance(raw, str) and raw in WANDER_BOOKSHELF_PAGE_SIZES else DEFAULTS["wander_bookshelf_page_size"]
    return WANDER_BOOKSHELF_PAGE_SIZES[key]


def validate_context_setting(key: str, value: Any) -> str | None:
    """Return a Chinese error string when a context setting payload is invalid."""
    if key == "social_private_history_mode":
        if not isinstance(value, str) or value not in SOCIAL_PRIVATE_HISTORY_MODES:
            return "对外社交私聊衔接方式无效"
    elif key == "social_private_history_count":
        if type(value) is not int or not 0 <= value <= 30:
            return "对外社交最近私聊条数需要是 0 到 30 的整数"
    elif key == "social_memory_recall_limit":
        if type(value) is not int or not 0 <= value <= 8:
            return "对外社交记忆召回条数需要是 0 到 8 的整数"
    elif key == "chat_merge_duplicate_events":
        if not isinstance(value, bool):
            return "同事件双卡自动合并开关需要布尔值"
    elif key == "chat_wander_fold_hours":
        if type(value) is not int or value not in CHAT_WANDER_FOLD_HOURS_OPTIONS:
            return "漫想归并时间窗仅支持 0、1、2 或 4 小时"
    elif key == "chat_ledger_scope":
        if not isinstance(value, str) or value not in CHAT_LEDGER_SCOPES:
            return "未销账注入范围设置无效"
    elif key == "chat_scp_top_k":
        if type(value) is not int or not 0 <= value <= 2:
            return "SCP 自动召回条数需要是 0 到 2 的整数"
    elif key == "wander_game_history_scope":
        if not isinstance(value, str) or value not in WANDER_GAME_HISTORY_SCOPES:
            return "游戏漫想历史范围设置无效"
    elif key == "wander_bookshelf_page_size":
        if not isinstance(value, str) or value not in WANDER_BOOKSHELF_PAGE_SIZES:
            return "书柜单页目录档位无效"
    return None
