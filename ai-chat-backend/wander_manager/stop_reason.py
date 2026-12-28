"""Short stop facts from persisted runtime causes, never generated accounts."""
from __future__ import annotations

import re

_UNSAFE_PUBLIC_RE = re.compile(
    r"(?:traceback|exception|error:|errno|http://|https://|C:\\|/Users/|\\\.venv|\.py\b)",
    re.I,
)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

_LISTEN_MUSIC_ERRORS = {
    "selection_llm_failed": "选歌模型请求失败，没能挑出歌曲。",
    "cache_fingerprint_not_found": "想听的曲目不在已缓存曲库里，没能取得歌曲材料。",
    "cache_fingerprint_missing": "想听的曲目不在已缓存曲库里，没能取得歌曲材料。",
    "cache_song_identity_missing": "这首曲目的歌曲标识不完整，没能取得歌曲材料。",
    "selection_json_invalid": "选歌结果格式无效，没能确定要听的歌。",
    "selection_json_missing": "选歌结果没有返回有效 JSON，没能确定要听的歌。",
    "selection_route_invalid": "选歌来源选项无效，没能确定要听的歌。",
    "search_keyword_missing": "选歌时没有给出搜索关键词，没能找歌。",
    "duplicate_recent_song": "挑中的歌和刚才或最近听过的重复了，这次没继续放。",
    "missing_reliable_song_material": "没能取到可确认曲目与歌手信息的歌曲材料。",
    "song_material_unavailable": "没能取到可确认曲目与歌手信息的歌曲材料。",
    "music_duration_unavailable": "选定的歌曲未能取得可靠时长，听歌未开始。",
    "playback_completion_unconfirmed": "外放已结束，但没能确认这首歌完整播完。",
}

_PLAY_GAME_ERRORS = {
    "cedartoy_rejected_action": "游戏服务拒绝了这一步操作，本步进度未确认。",
    "cedartoy_transport_error": "连接游戏服务失败或超时，这一步没能完成。",
    "invalid_game_move": "生成的游戏操作与当前画面不匹配，这一步没能执行。",
    "game_decision_unavailable": "模型没能给出有效的游戏操作决定，本次游玩停下了。",
    "detroit_action_not_on_screen": "想选的剧情选项不在当前画面里，这一步没能执行。",
}

_XHS_BROWSE_ERRORS = {
    "device_disconnected": "当时没连上手机，这次没能继续刷小红书。",
    "no_public_cards": "小红书页面没有刷到可阅读的新帖子。",
    "no_feed_cards": "小红书页面没有刷到可阅读的新帖子。",
    "no_new_feed_cards": "小红书推荐页没有刷到新帖子。",
    "profile_not_found": "在小红书搜索账号时，没有找到可核对的主页。",
    "invalid_profile_target": "主页目标没有解析清楚，这次没有操作手机。",
    "unlock_failed": "手机没能顺利解锁进入小红书。",
    "device_error": "手机端执行小红书浏览时出现设备异常。",
    "navigation_target_unconfirmed": "没能确认进入目标小红书页面，本次未继续。",
    "existing_editor_requires_attention": "小红书页面上还有未清空的编辑框，本次未操作。",
    "popup_detected": "小红书页面弹出弹窗阻挡了操作，本次停下了。",
}


def _safe_chinese_public_error(value: object) -> str:
    text = str(value or "").strip()
    if not text or len(text) > 120:
        return ""
    if _UNSAFE_PUBLIC_RE.search(text) or not _CJK_RE.search(text):
        return ""
    return text


def _ensure_period(text: str) -> str:
    return text if text.endswith(("。", "！", "？")) else f"{text}。"


def listen_music_error_text(code: str) -> str:
    clean = str(code or "").strip()
    if clean in _LISTEN_MUSIC_ERRORS:
        return _LISTEN_MUSIC_ERRORS[clean]
    if clean.startswith("playback_interrupted:"):
        return "歌曲外放中途中断了，没能完整听完。"
    return ""


def play_game_error_text(code: str) -> str:
    clean = str(code or "").strip()
    if clean in _PLAY_GAME_ERRORS:
        return _PLAY_GAME_ERRORS[clean]
    if clean.startswith("cedartoy_"):
        return "游戏服务未能完成这一步操作，存档停在上次确认的位置。"
    return ""


def news_failure_text(payload: dict | None, code: str = "") -> str:
    data = payload if isinstance(payload, dict) else {}
    query = str(data.get("query") or "").strip()[:80]
    pub = _safe_chinese_public_error(data.get("public_error"))
    status = str(data.get("status") or "").strip()
    err = str(code or "").strip()
    if status == "query_failed" or err == "news_query_failed":
        return "没能确定这次想看的新闻搜索词，没有发起搜索。"
    if status == "search_failed" or err == "news_search_failed":
        reason_part = pub or "联网搜索连接失败或超时"
        if query:
            return f"搜索「{query}」时，{reason_part}，没有取到新闻。"
        return f"{reason_part}，这次没能取到新闻。"
    if status == "empty_result" or err == "news_empty_result":
        if query:
            return f"搜索「{query}」没有返回有效的新闻内容。"
        return "新闻搜索没有返回有效的新闻内容。"
    if err == "missing_required_material":
        return "新闻搜索没有取到有效内容。"
    return ""


def xhs_inbox_failure(activity, nodes):
    if activity.get('activity_type') not in {'check_xiaohongshu_interactions', 'xhs_direct_messages'} or not nodes:
        return ''
    node = nodes[-1]
    if node.get('execution_status') != 'failed':
        return ''
    from xhs_interactions.blocked import BLOCKED_REASONS
    payload = node.get('source_payload') or {}
    code = payload.get('failure_code') or node.get('execution_error')
    if code == 'device_disconnected':
        subject = '评论和 @' if activity['activity_type'] == 'check_xiaohongshu_interactions' else '私信'
        if not payload.get('xhs_interactions') and not payload.get('batch_id'):
            return f'当时没连上 AI 的手机，这次没能查完小红书{subject}。'
    return BLOCKED_REASONS.get(code, '')


def _xhs_browse_failure(nodes) -> str:
    from .xhs_request import TASK_ERRORS
    from .xhs_readable_post import OPEN_ERRORS
    for node in reversed(nodes):
        payload = node.get('source_payload') or {}
        if message := OPEN_ERRORS.get(payload.get('status')):
            return message
        if payload.get('failure_stage') == 'task_compilation':
            if message := TASK_ERRORS.get(payload.get('status')):
                return message
        if node.get('execution_status') == 'failed' or node.get('state') == 'aborted':
            code = str(node.get('execution_error') or payload.get('status') or '').strip()
            if message := _XHS_BROWSE_ERRORS.get(code):
                return message
    return ''


def _activity_execution_failure(activity, nodes) -> str:
    act_type = str(activity.get('activity_type') or '').strip()
    for node in reversed(nodes):
        if node.get('execution_status') != 'failed' and node.get('state') != 'aborted':
            continue
        payload = node.get('source_payload') if isinstance(node.get('source_payload'), dict) else {}
        code = str(node.get('execution_error') or '').strip()
        abort = str(node.get('abort_reason') or '').strip()

        if act_type == 'browse_news':
            if msg := news_failure_text(payload, code):
                return msg
        elif act_type == 'listen_music':
            if msg := listen_music_error_text(code):
                return msg
            summary = str(node.get('source_summary') or '').strip()
            if '手机外放失败' in summary:
                return '歌曲外放失败，手机端没能确认完成播放。'
            if '外放失败' in summary:
                return '歌曲外放未能完成。'
        elif act_type == 'play_game':
            if msg := play_game_error_text(code):
                return msg
        elif act_type == 'power_schedule':
            if code in {'invalid_review_envelope', 'invalid_power_plan_response'}:
                return '电源托管规划没有收到有效的结构化方案，未改动电脑计划。'
            if code == 'schedule_rejected':
                outcome = payload.get('outcome') if isinstance(payload.get('outcome'), dict) else {}
                if safe_msg := _safe_chinese_public_error(outcome.get('message')):
                    return _ensure_period(safe_msg)
                return '电源计划校验未通过，未改动电脑计划。'
        elif act_type == 'browse_social_feed':
            if code == 'decision_failed':
                return '逛共域时没能完成有效的互动判断，这次没有操作。'
            if code == 'social_feed_visit_failed':
                return '逛共域未能完成读取或互动。'
        elif act_type == 'self_reflection':
            if code in {'model_returned_no_content', 'content_is_not_json_object', 'self_reflection_failed'} or abort == 'self_reflection_failed':
                return '自省模型这次没有返回有效内容，本次未形成自省记录。'
        elif act_type == 'keyword_expansion':
            if code == 'missing_required_material':
                return '这次随笔没有生成有效正文。'
        elif act_type == 'memory_fetch':
            if payload.get('memory_fetch_version') == 1 and payload.get('outcome') != 'found':
                from .memory_fetch_result import description
                if desc := description(payload):
                    return desc
            if code == 'missing_required_material':
                return '这次记忆检索没有取到新的回忆材料。'
        elif act_type == 'user_tracking':
            if code == 'invalid_sensory_parameters':
                return '查岗参数无效，没能取得足够的实时感知信息。'
        elif act_type == 'publish_xiaohongshu':
            if code == 'publication_recovered_without_replay':
                return '小红书创作中途中断，尚无可恢复的发布回执。'
        elif act_type == 'browse_bookmarks':
            if code == 'missing_required_material':
                return '这次逛书柜没有取到可阅读的新材料。'
            if code == 'bookmark_action_failed':
                return '书柜材料已读到，但收藏操作未能完成。'

        if code == 'missing_required_material':
            return '未能取到这次活动所需的材料。'
    return ''


def stop_reason_text(activity, nodes):
    summary = _activity_stop(activity, nodes)
    reason = activity.get('settlement_reason')
    if nodes and reason in ('natural_stop', 'goal_reached', 'plan_horizon', 'timer_ended'):
        node = nodes[-1]
        selection = (node.get('source_payload') or {}).get('material_selection') or {}
        if activity.get('activity_type') == 'browse_bookmarks' and selection.get('reason') == 'chosen_stop':
            from .bookmark_selection import describe
            return describe('chosen_stop')
        retry = (node.get('source_payload') or {}).get('immediate_retry') or {}
        if node.get('execution_status') == 'skipped' and retry.get('last_reason'):
            return '重新选择后仍未能执行。' + retry['last_reason']
    if (activity.get('activity_type') == 'browse_xiaohongshu' and reason == 'execution_error'
            and nodes and nodes[-1].get('execution_status') in {'failed', 'skipped'}):
        acquired = [n for n in nodes[:-1] if n.get('execution_status') == 'succeeded']
        if acquired:
            return f'前面已取得 {len(acquired)} 篇帖子。下一篇未完成。' + summary
    if activity.get('activity_type') == 'browse_bookmarks' and nodes and reason in ('user_interrupt', 'execution_error'):
        node = nodes[-1]
        selection = (node.get('source_payload') or {}).get('material_selection') or {}
        if node.get('execution_status') == 'failed' and selection.get('status') == 'failed':
            from .bookmark_selection import describe
            detail = describe(selection.get('reason'), selection)
            return summary + detail if reason == 'user_interrupt' else detail
    return summary


def _activity_stop(activity, nodes):
    reason = activity.get('settlement_reason')
    cause = activity.get('abort_reason')
    if cause == 'not_started_after_user_interrupt':
        return '前面的活动被中断，这项活动还没开始。'
    if cause == 'not_started_after_prior_execution_error':
        return '前面的活动出了问题，这项活动还没开始。'
    if reason == 'user_interrupt':
        if cause == 'user_message':
            return '人类伙伴发来消息，活动中断了。'
        if cause == 'manual_stop':
            return '人类伙伴关闭了漫想，活动中断了。'
        if any(node.get('abort_reason') == 'process_exit' for node in nodes):
            return '后端进程退出，活动中断了。'
        return '活动收到中断请求，停下了。'
    if reason == 'execution_error':
        if inbox_reason := xhs_inbox_failure(activity, nodes):
            return inbox_reason
        if activity.get('activity_type') == 'browse_xiaohongshu':
            if xhs_reason := _xhs_browse_failure(nodes):
                return xhs_reason
        if any(node.get('abort_reason') == 'recovery_running' for node in nodes):
            return '后端重启恢复时发现这项活动仍在执行中，因此中止了。'
        if any(node.get('abort_reason') in {'node_review_unavailable', 'node_review_failed'} for node in nodes):
            return '节点回顾未能完成，活动中断了。'
        if detail := _activity_execution_failure(activity, nodes):
            return detail
        return '活动执行时出了问题，中断了。'
    if reason == 'game_stop':
        return '人类伙伴结束了这次游戏邀请，活动停下了。'
    return ''
