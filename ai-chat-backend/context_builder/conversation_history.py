"""Shared projection of selected chronicle records into conversational history."""
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import json
import logging
import re
from typing import Any, Dict

from message_roles import is_ui_only_role
from .text_utils import build_tool_history_fact, strip_internal_history_markers

logger = logging.getLogger(__name__)


@dataclass
class MemoryItem:
    """记忆项"""
    id: str
    content: str
    similarity: float
    importance: float
    bucket: str
    source: str  # "ob_rev", "conversation"
    metadata: Dict[str, Any] = field(default_factory=dict)


def daily_memory_items(rows, session_id):
    """Keep the shared daily event view, long cards and message provenance."""
    # Main chat and push history use the same legacy/new event read
    # boundary.  The provider never receives role=event directly.
    from context_builder.event_history_adapter import adapt_history_for_context
    # Main chat reads the bounded daily-entry view; offline day-end and
    # cognitive maintenance keep their full experience projection.
    filtered_messages = adapt_history_for_context(
        rows, for_provider=True, wander_level="daily")

    for i, msg in enumerate(filtered_messages):
        msg_id = msg.get("message_id") or msg.get("id") or ""

        # 解析 voice_attachment（人类伙伴语音元数据 JSON 串 → dict，供上下文注入 （语音·tone） 标记）
        _va_raw = msg.get("voice_attachment")
        _va_meta = None
        if _va_raw:
            try:
                _va_meta = json.loads(_va_raw) if isinstance(_va_raw, str) else _va_raw
            except Exception:
                _va_meta = None

        _content = str(msg.get("content", ""))
        if msg.get("role") != "user" and not msg.get('notification_projection'):
            from tool_action_protocol import strip_tool_protocol_text
            _content = strip_tool_protocol_text(_content)
        if msg.get("role") == "user" and msg.get("long_text_card"):
            try:
                from long_text_cards import card_for_history
                from settings_manager import get_setting
                _card = msg.get("long_text_card")
                if isinstance(_card, str):
                    _card = json.loads(_card)
                _card_text = card_for_history(
                    _card,
                    bool(get_setting("longTextCardFullContext")),
                )
                if _card_text:
                    _content = f"{_content}\n{_card_text}" if _content else _card_text
            except Exception as _card_exc:
                logger.warning("长文卡片历史注入跳过: %s", type(_card_exc).__name__)
        if msg.get("event_type") == "rift_game":
            _content = f"[裂隙档案·虚构共同游玩] {_content}"
        yield MemoryItem(
            id=f"conversation_{session_id}_{i}_{hashlib.md5(str(msg.get('content', '')).encode()).hexdigest()[:8]}",
            content=f"{msg.get('role', 'unknown')}: {_content}",
            similarity=0.5,
            importance=0.6,  # 对话消息中等重要性
            bucket="short_term",
            source="conversation",
            metadata={
                "role": msg.get("role"),
                "timestamp": msg.get("timestamp"),
                "session_id": session_id,
                "message_id": msg_id,
                "is_active_topic": True,  # 标记为活跃话题
                "reasoning_content": msg.get("reasoning_content"),
                # 仅保留已持久化的短工具摘要；原始 tool_calls/参数/图片不进上下文。
                "tool_summary": msg.get("tool_summary"),
                # 只交给展示边界提取执行事实；helper 不读取参数/extra_data。
                "tool_calls": msg.get("tool_calls"),
                "is_wander": bool(msg.get("is_wander")) or str(msg_id).startswith("wander_"),
                "is_sentinel": bool(msg.get("is_sentinel")) or str(msg_id).startswith("sentinel_"),
                "is_reminder": bool(msg.get("is_reminder")) or str(msg_id).startswith("reminder_"),
                "event_type": str(msg.get("event_type") or ""),
                "notification_projection": bool(msg.get("notification_projection")),
                "provider_internal": bool(msg.get("_provider_internal")),
                "_shared_card_history": msg.get('_shared_card_history'),
                "wander_identity": msg.get('_wander_identity'),
                "wander_tier": msg.get('_wander_tier'),
                "voice_attachment": _va_meta,  # 人类伙伴语音元数据 {path,text,duration,tone}
            }
        )

_WANDER_BURST_IDLE_SECONDS = 15 * 60
_WANDER_BURST_ANCHORS: dict[str, tuple[str, datetime, datetime]] = {}


def _wander_projection_now(mems, now: datetime) -> datetime:
    """Freeze wander aging/folding clock during an active chat burst to preserve prefix cache."""
    session_id = ""
    for item in mems:
        meta = getattr(item, "metadata", None)
        if isinstance(meta, dict) and meta.get("session_id"):
            session_id = str(meta["session_id"])
            break
    if not session_id:
        return now
    day_key = now.strftime("%Y-%m-%d")
    cached = _WANDER_BURST_ANCHORS.get(session_id)
    if cached is not None:
        cached_day, anchor_now, last_seen = cached
        if cached_day == day_key and 0 <= (now - last_seen).total_seconds() <= _WANDER_BURST_IDLE_SECONDS:
            _WANDER_BURST_ANCHORS[session_id] = (day_key, anchor_now, now)
            return anchor_now
    _WANDER_BURST_ANCHORS[session_id] = (day_key, now, now)
    return now


def render_history(mems, recipe_key, excluded_event_ids=()):
    """Format the selected history once, retaining roles and source ownership."""
    from .ingredients import format_relative_time
    result = []
    mems = [m for m in mems if getattr(m, 'metadata', {}).get('message_id') not in excluded_event_ids]
    from .workshop_material_projection import reproject_selected_messages
    mems = reproject_selected_messages(mems)
    from api_sources.model_context import labels_for_ids
    generation_models = labels_for_ids(
        (getattr(m, 'metadata', {}).get('message_id') or getattr(m, 'id', '') for m in mems))
    # Strong feelings may stay in context all day, but keep the full
    # prose bounded; older strong events degrade to a one-line brief.
    wall_now = datetime.now().astimezone()
    now = _wander_projection_now(mems, wall_now) if recipe_key == "FULL_CHAT" else wall_now
    full_strong_ids = set()
    if recipe_key == 'FULL_CHAT':
        from context_builder.wander_event_projection import RETENTION_STRONG, retention_tier
        strong_ids = []
        for event_message in mems:
            event_meta = getattr(event_message, 'metadata', {}) if hasattr(event_message, 'metadata') else {}
            if event_meta.get('event_type') != 'wander_activity':
                continue
            if retention_tier(event_meta.get('tool_calls')) == RETENTION_STRONG:
                strong_ids.append(str(event_meta.get('message_id') or getattr(event_message, 'id', '') or ''))
        full_strong_ids = set(strong_ids[-5:])
    for m in mems:
        meta = getattr(m, 'metadata', {}) if hasattr(m, 'metadata') else {}
        role = meta.get('role', 'user')
        if is_ui_only_role(role):
            continue  # 未投影的 divider/notification 仍只供 UI
        ts = meta.get('timestamp', '')
        speech_index = len(result)
        if role == 'assistant' and meta.get('_shared_card_history'):
            result.append({'role': 'assistant', 'name': 'mirrow_inner_record',
                           'content': '[随消息交付的卡片记录]\n' + meta['_shared_card_history'],
                           '_ts': ts, '_section': 'tool_history_fact',
                           '_message_id': meta.get('message_id') or getattr(m, 'id', '')})
        if meta.get('provider_internal'):
            from .text_utils import strip_legacy_speaker_prefix
            content_text = strip_legacy_speaker_prefix(str(getattr(m, 'content', '') or ''), role)
            tier = meta.get('wander_tier')
            if not tier and meta.get('event_type') == 'wander_activity':
                tier = 'strong' if content_text.startswith('（强烈感想）') or '（强烈感想）' in content_text[:40] else 'normal'
            mid_str = str(meta.get('message_id') or getattr(m, 'id', '') or '')
            keep_full = (tier == 'strong' and mid_str in full_strong_ids)
            result.append({'role': 'assistant', 'name': 'mirrow_inner_record',
                'content': content_text,
                '_ts': ts, '_section': 'wander_activity_event' if meta.get('event_type') == 'wander_activity' else 'tool_history_fact',
                '_message_id': mid_str,
                '_wander_identity': meta.get('wander_identity'),
                **({'_keep_full_wander': True} if keep_full else {})})
            continue
        from context_builder.text_utils import strip_legacy_speaker_prefix
        if meta.get('event_type') == 'wander_activity' and role == 'system':
            from context_builder.wander_event_projection import (
                format_wander_activity_event, format_wander_activity_for_chat,
            )
            content = str(getattr(m, 'content', '') or '')
            message_id = str(meta.get('message_id') or getattr(m, 'id', '') or '')
            if meta.get('notification_projection'):
                fact_text = content
            elif recipe_key == 'FULL_CHAT':
                fact_text, _tier = format_wander_activity_for_chat(
                    content, meta.get('tool_calls'), message_id,
                    timestamp=str(ts or ''), now=now,
                    strong_full=message_id in full_strong_ids)
            else:
                fact_text = format_wander_activity_event(
                    content, meta.get('tool_calls'), message_id,
                    level='experience', timestamp=str(ts or ''), live_reading=True)
            from .provider_presentation import internal_event_message
            from context_builder.provider_event_humanizer import clean_wander_projection_text
            fact = internal_event_message({'timestamp': ts, 'event_type': 'wander_activity'}, fact_text)
            fact['content'] = clean_wander_projection_text(str(fact.get('content') or ''))
            result.append({**fact, '_ts': ts,
                           '_message_id': message_id,
                           '_section': 'wander_activity_event',
                           **({'_keep_full_wander': True} if message_id in full_strong_ids else {})})
            continue
        content = str(getattr(m, 'content', '')) if hasattr(m, 'content') else str(m)
        # 只剥离明确识别出的旧式说话人前缀。普通正文中的
        # ``: `` 可能承载否定、条件或引用，不能据此猜测说话人。
        from context_builder.text_utils import strip_legacy_speaker_prefix
        content = strip_legacy_speaker_prefix(content, role)
        # 近期错误版本可能把内部说话人标签写进了助手正文；不让污染继续回灌。
        if role == "assistant":
            import re as _re
            content = _re.sub(r'^\s*[Kk]\s*[：:]\s*', '', content, count=1)
            content = strip_internal_history_markers(content)
            from tool_action_protocol import strip_tool_protocol_text
            content = strip_tool_protocol_text(content)
        time_label = format_relative_time(ts)
        is_wander = meta.get('is_wander')
        is_sentinel = meta.get('is_sentinel')
        is_reminder = meta.get('is_reminder')
        # 主聊天由 API role 区分说话人，正文不混入姓名标签；普通 assistant
        # 也不加时间，避免模型在回复中模仿时间/说话人前缀。
        if is_sentinel:
            label = f"[🛡️ {time_label}] " if time_label else "[🛡️] "
        elif is_reminder:
            label = f"[⏰ {time_label}] " if time_label else "[⏰] "
        elif is_wander:
            label = f"[💭 {time_label}] " if time_label else "[💭] "
        elif role == "user":
            label = f"[{time_label}] " if time_label else ""
            # 人类伙伴语音消息：附加 （语音·tone） 元信息（对齐昨日对话格式，trap 229 语义同 [🛡️]/[💭] label）
            _va = meta.get("voice_attachment")
            if _va and isinstance(_va, dict):
                _tone = _va.get("tone") if _va.get('input_preparation') != 'native' else None
                label += f"（语音·{_tone}）" if _tone else "（语音）"
        elif role == "assistant":
            label = ""
        elif time_label:
            label = f"[{time_label}] "
        else:
            label = ""
        generation_model = generation_models.get(str(meta.get('message_id') or getattr(m, 'id', '')))
        model_header = f'【生成模型：{generation_model}】\n' if role == 'assistant' and generation_model else ''
        result.insert(speech_index, {"role": role, "content": f"{model_header}{label}{content}", "_ts": ts,
                       "_section": "conversation_messages", "_is_wander": bool(is_wander),
                       "_message_id": meta.get("message_id") or getattr(m, "id", ""),
                       "_spoken_content": content})
        fact = build_tool_history_fact(role, meta.get("tool_summary"), meta.get("tool_calls"), meta.get('event_type', ''))
        if fact:
            fact_role = 'assistant' if role == 'assistant' else 'system'
            # One source heading; legacy markers stay in the storage
            # adapter, not as another template for AI's natural reply.
            provider_fact = fact.removeprefix('[历史行为事实] ')
            provider_fact = '\n'.join('你' + line[1:] if line.startswith('K') else line
                                      for line in provider_fact.splitlines())
            result.append({"role": fact_role, "content": '[内在活动记录]\n' + provider_fact,
                           "_ts": ts, "_section": "tool_history_fact",
                           "_message_id": meta.get('message_id') or getattr(m, 'id', ''),
                           **({'name': 'mirrow_inner_record'} if fact_role == 'assistant' else {})})
    if recipe_key == 'FULL_CHAT':
        from context_builder.context_settings import get_chat_event_config
        _, fold_hours = get_chat_event_config()
        if fold_hours > 0:
            result = _fold_older_wander_events(result, now=now, fold_hours=fold_hours)
    for item in result:
        item.pop('_keep_full_wander', None)
    return result


def _period_bucket(ts_str: str) -> tuple[str, str]:
    try:
        dt = datetime.fromisoformat(str(ts_str or '').replace('Z', '+00:00'))
        date_label = dt.strftime('%Y-%m-%d')
        hour = dt.hour
        if hour < 6:
            period = '凌晨'
        elif hour < 9:
            period = '清晨'
        elif hour < 12:
            period = '上午'
        elif hour < 14:
            period = '中午'
        elif hour < 18:
            period = '下午'
        else:
            period = '晚间'
        return date_label, period
    except (TypeError, ValueError):
        return '', '较早'


def _wander_bullet(item: dict) -> str:
    from context_builder.provider_event_humanizer import clean_wander_projection_text as _clean_wander_projection_text

    content = str(item.get('content') or '').strip()
    lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
    if lines and lines[0].startswith('[') and '内在活动记录' in lines[0]:
        lines = lines[1:]
    if not lines:
        return ''
    first = lines[0]
    for prefix in ('你当时的漫想：', '你当时的虚构游戏漫想：', 'AI 的漫想事件：', 'AI 的虚构游戏漫想事件：'):
        if first.startswith(prefix):
            first = first[len(prefix):].strip()
            break
    first = _clean_wander_projection_text(first)
    rest = _clean_wander_projection_text(lines[1]) if len(lines) > 1 else ''
    if rest:
        first_norm = re.sub(r'\s+', '', first)
        rest_norm = re.sub(r'\s+', '', rest)
        if len(first_norm) >= 10 and rest_norm.startswith(first_norm[:10]):
            summary = rest[:90].rstrip() + ('…' if len(rest) > 90 else '')
        else:
            if len(rest) > 70:
                rest = rest[:70].rstrip() + '…'
            summary = f"{first} {rest}"
    else:
        summary = first
    ts_str = str(item.get('_ts') or '')
    hhmm = ts_str[11:16] if len(ts_str) >= 16 and ts_str[10] in ('T', ' ') else ''
    return f"- {hhmm + ' ' if hhmm else ''}{summary}"


def _fold_older_wander_events(items: list[dict], *, now: datetime, fold_hours: int) -> list[dict]:
    """Fold older normal/weak wander cards per period between chat turns."""
    from context_builder.wander_event_projection import seconds_since
    cutoff_seconds = fold_hours * 3600

    # Identify foldable indices and group them into (span_id, date_label, period) buckets.
    span_id = 0
    buckets: dict[tuple[int, str, str], list[int]] = {}
    for idx, item in enumerate(items):
        role = item.get('role')
        is_chat = role == 'user' or (role == 'assistant' and item.get('name') != 'mirrow_inner_record')
        if is_chat:
            span_id += 1
            continue
        if item.get('_section') != 'wander_activity_event' or item.get('_keep_full_wander'):
            continue
        age = seconds_since(str(item.get('_ts') or ''), now)
        if age is None or age <= cutoff_seconds:
            continue
        date_label, period = _period_bucket(str(item.get('_ts') or ''))
        buckets.setdefault((span_id, date_label, period), []).append(idx)

    replace_at: dict[int, dict] = {}
    skip_indices: set[int] = set()
    for (_sid, date_label, period), indices in buckets.items():
        if len(indices) < 2:
            continue
        bullets = [b for b in (_wander_bullet(items[i]) for i in indices) if b]
        if len(bullets) < 2:
            continue
        last_item = items[indices[-1]]
        heading_prefix = f"{date_label} " if date_label else ""
        header = f"[{heading_prefix}{period}较早漫想简记（共 {len(bullets)} 项）]"
        folded = {
            'role': 'assistant',
            'name': 'mirrow_inner_record',
            'content': header + '\n' + '\n'.join(bullets),
            '_ts': last_item.get('_ts', ''),
            '_section': 'wander_activity_event',
            '_message_id': last_item.get('_message_id', ''),
            '_wander_identity': last_item.get('_wander_identity'),
        }
        last_idx = indices[-1]
        for i in indices[:-1]:
            skip_indices.add(i)
        replace_at[last_idx] = folded

    if not skip_indices:
        return items
    return [replace_at.get(i, item) for i, item in enumerate(items) if i not in skip_indices]


def fallback_history(rows, session_id):
    from .status_history import history_sort_key
    from .wander_narration import narrate
    items = render_history(list(daily_memory_items(rows, session_id)), 'FULL_CHAT')
    return narrate(sorted(items, key=history_sort_key))
