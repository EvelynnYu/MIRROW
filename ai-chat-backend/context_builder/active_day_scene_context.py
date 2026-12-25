"""Shared read-only, source-attributed active-day context for internal consumers."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

from time_utils import parse_ts


async def read_active_day_scene_material(session_id: str):
    """Resolve the active day once; reading cannot close or digest its boxes."""
    if not session_id:
        return None
    from memory_v2 import scene_digest_runtime
    from conversation_manager_v2 import resolve_active_date
    active_date = await asyncio.to_thread(resolve_active_date, session_id)
    cutoff = await scene_digest_runtime.completed_before(active_date)

    def read():
        from event_chronicle import get_global_chronicle
        from memory_v2.conversation_source import ConversationSource
        from memory_v2.scene_material import read_scene_material

        source = ConversationSource(get_global_chronicle().db_path,
                                    canonical_sessions_only=True)
        # A new topic/session does not remove earlier main-chat boxes from AI's day.
        for attempt in range(2):
            try:
                return read_scene_material(source, active_date, completed_before=cutoff)
            except ValueError as exc:
                if attempt or str(exc) != "scene_material_source_changed":
                    raise

    return await asyncio.to_thread(read)


@dataclass(frozen=True)
class _Unit:
    timestamp: str
    ordinal: int
    kind: str
    text: str


def _raw_text(message, source_ref, *, speaker):
    role = message["role"]
    kind = message.get("source_kind") or source_ref.get("source_kind", "chat")
    event_type = source_ref.get("source_event_type", "")
    label = {"user": "人类伙伴", "assistant": speaker, "event": "事件记录",
             "notification": "系统通知", "system": "系统"}.get(role, role)
    if role == "assistant" and kind in {"wander", "sentinel", "reminder"}:
        label += "·" + {"wander": "漫想", "sentinel": "哨兵", "reminder": "提醒"}[kind]
        provenance = "[历史通信原话：AI 当时发给人类伙伴的主动消息]"
    elif event_type == "wander_activity":
        provenance = "[已发生的漫想经历：事件回执与选留感受]"
    else:
        provenance = ""
    clock = parse_ts(message["timestamp"]).strftime("%Y-%m-%d %H:%M")
    return "\n".join(part for part in (provenance, f"[{clock}｜{label}] {message['content']}") if part)



def _verify_source_row(row, msg, ref):
    ref_et = ref.get('source_event_type')
    if ref_et == 'wander_activity':
        from memory_v2.source_projection import memory_source_content
        return (
            row.get('timestamp') == msg.get('timestamp')
            and row.get('role') == msg.get('role')
            and row.get('event_type') == ref_et
            and (not ref.get('session_id') or row.get('session_id') == ref['session_id'])
            and memory_source_content(row) == msg.get('content')
        )
    if ref_et in {'workshop_event', 'ui_action:visit_workshop'}:
        return (
            row.get('timestamp') == msg.get('timestamp')
            and row.get('role') == msg.get('role')
            and row.get('event_type') == ref_et
            and (not ref.get('session_id') or row.get('session_id') == ref['session_id'])
        )
    return True


def _apply_scene_workshop_compaction(units, raw_units, by_id, overrides, skipped_workshop_ids, *, speaker):
    """Apply workshop/invite/wander overrides and collapse redundant workshop units."""
    from .event_history_adapter import (
        _compact_earlier_workshop_retry,
        _is_redundant_visit_finish_after_share,
        _is_workshop_share_assistant,
        _seconds_between,
        _select_workshop_group_content,
        _workshop_activity_job_id,
        _workshop_card_info,
    )
    dropped_ordinals = set()
    unit_contents = {}
    unit_labels = {}
    for index, unit in enumerate(units):
        if unit.kind != 'raw':
            continue
        message, ref, label = raw_units[unit.ordinal]
        mid = message['message_id']
        if mid in skipped_workshop_ids:
            dropped_ordinals.add(unit.ordinal)
            continue
        replacement = overrides.get(mid)
        if not replacement:
            continue
        ref_et = ref.get('source_event_type')
        if ref_et == 'wander_activity':
            new_label = label.replace('原文', '来源记录') + '｜漫想简记，详情可查'
            view = {**message, 'content': replacement}
        elif ref_et == 'workshop_event':
            new_label = label.replace('原文', '来源记录') + '｜工作坊简记'
            view = {**message, 'content': replacement}
        elif ref_et == 'ui_action:visit_workshop':
            new_label = label.replace('原文', '来源记录') + '｜工作坊界面邀请'
            view = {**message, 'role': 'system', 'content': replacement}
        else:
            new_label = label
            view = {**message, 'content': replacement}
        unit_contents[unit.ordinal] = replacement
        unit_labels[unit.ordinal] = new_label
        units[index] = _Unit(unit.timestamp, unit.ordinal, 'raw',
                             f'[{new_label}]\n' + _raw_text(view, ref, speaker=speaker))
    if dropped_ordinals:
        units = [u for u in units if u.ordinal not in dropped_ordinals]

    idx = 0
    while idx < len(units):
        unit = units[idx]
        if unit.kind != 'raw':
            idx += 1
            continue
        msg, ref, _orig_label = raw_units[unit.ordinal]
        mid = msg['message_id']
        if ref.get('source_event_type') != 'workshop_event' or mid not in by_id or unit.ordinal not in unit_contents:
            idx += 1
            continue
        cur_job, _, _ = _workshop_card_info(by_id[mid])
        group = [idx]
        j = idx + 1
        while j < len(units):
            nxt = units[j]
            if nxt.kind != 'raw':
                break
            nxt_msg, nxt_ref, _ = raw_units[nxt.ordinal]
            nxt_mid = nxt_msg['message_id']
            if nxt_ref.get('source_event_type') != 'workshop_event' or nxt_mid not in by_id or nxt.ordinal not in unit_contents:
                break
            nxt_job, _, _ = _workshop_card_info(by_id[nxt_mid])
            dt = _seconds_between(raw_units[units[group[-1]].ordinal][0]['timestamp'], nxt_msg['timestamp'])
            same_job = bool(cur_job and nxt_job == cur_job)
            if same_job or (dt is not None and dt <= 1800):
                group.append(j)
                j += 1
            else:
                break
        if len(group) > 1:
            temp_group = [
                {
                    'message_id': raw_units[units[g_i].ordinal][0]['message_id'],
                    'timestamp': raw_units[units[g_i].ordinal][0]['timestamp'],
                    'content': unit_contents[units[g_i].ordinal],
                    'tool_calls': by_id[raw_units[units[g_i].ordinal][0]['message_id']].get('tool_calls'),
                }
                for g_i in group
            ]
            best_item, merged_text = _select_workshop_group_content(temp_group, by_id)
            keep_pos = next(g_i for g_i in group if raw_units[units[g_i].ordinal][0]['message_id'] == best_item['message_id'])
            keep_unit = units[keep_pos]
            keep_msg, keep_ref, keep_orig_label = raw_units[keep_unit.ordinal]
            keep_label = unit_labels.get(keep_unit.ordinal, keep_orig_label)
            unit_contents[keep_unit.ordinal] = merged_text
            units[keep_pos] = _Unit(
                keep_unit.timestamp, keep_unit.ordinal, 'raw',
                f'[{keep_label}]\n' + _raw_text({**keep_msg, 'content': merged_text}, keep_ref, speaker=speaker),
            )
            for g_i in group:
                if g_i != keep_pos:
                    dropped_ordinals.add(units[g_i].ordinal)
        idx = j
    if dropped_ordinals:
        units = [u for u in units if u.ordinal not in dropped_ordinals]

    dedup_drops = set()
    for i, unit in enumerate(units):
        if unit.kind != 'raw' or unit.ordinal in dedup_drops:
            continue
        msg, ref, _ = raw_units[unit.ordinal]
        mid = msg['message_id']
        if ref.get('source_event_type') != 'workshop_event' or mid not in by_id or unit.ordinal not in unit_contents:
            continue
        cur_text = unit_contents[unit.ordinal]
        if _is_redundant_visit_finish_after_share(cur_text):
            has_prior = False
            for m in range(max(0, i - 3), i):
                prev = units[m]
                if prev.kind != 'raw' or prev.ordinal in dedup_drops:
                    continue
                prev_msg, prev_ref, _ = raw_units[prev.ordinal]
                if prev_ref.get('source_event_type') == 'workshop_event' or _is_workshop_share_assistant(prev_msg):
                    dt = _seconds_between(prev_msg.get('timestamp'), msg.get('timestamp'))
                    if dt is not None and dt <= 180:
                        has_prior = True
                        break
            if has_prior:
                dedup_drops.add(unit.ordinal)
                continue
        for k in range(i + 1, min(len(units), i + 5)):
            other = units[k]
            if other.kind != 'raw':
                break
            other_msg, other_ref, _ = raw_units[other.ordinal]
            other_et = other_ref.get('source_event_type') or ''
            if other_msg.get('role') in {'user', 'assistant'} and not _is_workshop_share_assistant(other_msg):
                break
            if other_et == 'wander_activity':
                dt = _seconds_between(msg.get('timestamp'), other_msg.get('timestamp'))
                other_body = unit_contents.get(other.ordinal) or str(other_msg.get('content') or '')
                if dt is not None and dt <= 300 and ('工作坊' in other_body or '工单' in other_body):
                    if '成品：' in cur_text and '成品：' not in other.text:
                        units[k] = _Unit(other.timestamp, other.ordinal, other.kind, other.text + '\n' + cur_text)
                    dedup_drops.add(unit.ordinal)
                    break
    if dedup_drops:
        units = [u for u in units if u.ordinal not in dedup_drops]

    idx = 0
    while idx < len(units):
        cur = units[idx]
        if cur.kind != 'raw':
            idx += 1
            continue
        _, cur_ref, _ = raw_units[cur.ordinal]
        cur_job = _workshop_activity_job_id(cur.text) if cur_ref.get('source_event_type') == 'wander_activity' else ''
        if not cur_job:
            idx += 1
            continue
        j = idx + 1
        while j < len(units):
            nxt = units[j]
            if nxt.kind != 'raw':
                break
            _, nxt_ref, _ = raw_units[nxt.ordinal]
            if nxt_ref.get('source_event_type') != 'wander_activity':
                break
            if _workshop_activity_job_id(nxt.text) != cur_job:
                break
            j += 1
        if j - idx > 1:
            for k in range(idx, j - 1):
                u = units[k]
                units[k] = _Unit(u.timestamp, u.ordinal, u.kind, _compact_earlier_workshop_retry(u.text))
        idx = j
    return units


def render_active_day_scene_context(material, *, speaker="AI", exclude_message_ids=(),
                                    source_rows=None, source_db_path=None, wander_db_path=None,
                                    evidence_index=None):
    """Chronological summaries/raw, preserving AI's communication and uncovered acts.

    Summary source IDs describe actual impressions, not the box's full source
    partition. AI-only rows may be non-events in the mainline memory encoder;
    those receipts still belong to the short-term background of AI's life.
    """
    from memory_v2.scene_material import render_scene_material
    import sqlite3

    excluded = set(exclude_message_ids)
    units = []
    raw_units = {}
    for box in material.get("boxes", ()):
        for segment in box.get("segments", ()):
            refs = {ref["message_id"]: ref for ref in segment.get("source_refs", ())}
            summary_ids = set(segment.get("summary_source_message_ids", refs))
            use_summary = (box["state"] == "closed" and segment["kind"] == "summary"
                           and not excluded.intersection(summary_ids))
            if use_summary and segment.get('summary'):
                stage = "日结印象" if segment["stage"] == "settled" else "初步印象"
                text = render_scene_material({"boxes": [{"segments": [segment]}]}, include_communications=False)
                heading = '半日短记' if segment['stage'] == 'half_day' else f'已关闭盒·{stage}，派生摘要'
                units.append(_Unit(segment["start_ts"], len(units), "summary",
                                   f"[{heading}]\n{text}"))
            label = ("开放盒原文" if box["state"] == "open" else
                     "已关闭盒保留来源" if use_summary else
                     "已关闭盒原文兜底·摘要缺失、待消化、已失效或当前活动另行提供")
            communications = {item['message_id']: item['summary']
                              for item in segment.get('communication_summaries', ())}
            for message in segment.get("messages", ()):
                mid = message.get("message_id", "")
                if mid in excluded or not str(message.get("content") or "").strip():
                    continue
                from memory_v2.formal_box_policy import VERSION as FORMAL_VERSION
                if use_summary and mid in summary_ids and (segment.get('summary_contract') == FORMAL_VERSION
                                                          or segment['stage'] == 'half_day'):
                    continue
                ref = refs.get(mid, {})
                communication = (message['role'] in {'user', 'assistant'}
                                 and (not ref.get('source_event_type') or
                                      (message.get('source_kind') or ref.get('source_kind'))
                                      in {'wander', 'sentinel', 'reminder'}))
                if use_summary and communication and mid in communications:
                    author = '人类伙伴' if message['role'] == 'user' else speaker
                    clock = parse_ts(message['timestamp']).strftime('%Y-%m-%d %H:%M')
                    kind = message.get('source_kind') or ref.get('source_kind')
                    if message['role'] == 'assistant' and kind in {'wander', 'sentinel', 'reminder'}:
                        author += '·' + {'wander': '漫想', 'sentinel': '哨兵', 'reminder': '提醒'}[kind]
                    units.append(_Unit(message['timestamp'], len(units), 'communication_summary',
                        f'[已关闭盒·通信摘要｜{clock}｜{author}] {communications[mid]}'))
                    continue
                uncovered_activity = (ref.get("source_event_type") == "wander_activity"
                                      and mid not in summary_ids)
                if use_summary and not (communication or uncovered_activity):
                    continue
                raw_label = '当日原话' if segment['stage'] == 'half_day' else label
                if (evidence_index is not None and message['role'] in {'user', 'assistant'}
                        and (not ref.get('source_event_type') or communication)):
                    short_id = 'H' + str(len(evidence_index) + 1)
                    author = '人类伙伴' if message['role'] == 'user' else speaker
                    evidence_index[short_id] = {
                        'message_id': mid, 'role': message['role'], 'speaker': author,
                        'timestamp': message['timestamp'], 'content': message['content'],
                        'content_digest': ref.get('content_digest', ''),
                        'source_kind': message.get('source_kind') or ref.get('source_kind', 'chat'),
                    }
                    raw_label += f'｜原话索引 {short_id}｜说话人 {author}'
                text = _raw_text(message, ref, speaker=speaker)
                raw_units[len(units)] = (message, ref, raw_label)
                units.append(_Unit(message["timestamp"], len(units), "raw", f"[{raw_label}]\n{text}"))
    units.sort(key=lambda unit: (parse_ts(unit.timestamp), unit.ordinal))
    # Only raw records actually selected above can cover another projection.
    # Closed-box summaries, exclusions, and missing sources never count.
    if any(ref.get('source_event_type') in {'wander_activity', 'workshop_event', 'ui_action:visit_workshop'}
           for _, ref, _ in raw_units.values()):
        from pathlib import Path
        ordered = [raw_units[unit.ordinal][0] for unit in units if unit.kind == 'raw']
        by_id = {}
        overrides = {}
        skipped_workshop_ids = set()
        try:
            if source_rows is None:
                from contextlib import closing
                path = Path(source_db_path or Path(__file__).resolve().parents[1] / 'events' / 'event_chronicle.db')
                source_rows = []
                if path.is_file():
                    ids = [row['message_id'] for row in ordered]
                    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True, timeout=1)) as conn:
                        conn.row_factory = sqlite3.Row
                        conn.execute('PRAGMA query_only=ON')
                        for start in range(0, len(ids), 400):
                            batch = ids[start:start+400]
                            source_rows.extend(dict(row) for row in conn.execute(
                                'SELECT message_id,session_id,role,event_type,timestamp,content,tool_calls FROM conversation_messages WHERE message_id IN ('
                                + ','.join('?' for _ in batch) + ')', batch))
            by_id = {row['message_id']: row for row in source_rows}
            selected = {message['message_id']: (message, ref) for message, ref, _ in raw_units.values()}
            by_id = {mid: row for mid, row in by_id.items() if mid in selected and _verify_source_row(row, selected[mid][0], selected[mid][1])}
            raw = [by_id[row['message_id']] for row in ordered if row['message_id'] in by_id]
            from .wander_event_projection import inner_event_text
            overrides = {row['message_id']: inner_event_text(row, frozen_only=True)
                         for row in raw if row.get('event_type') == 'wander_activity'}
            from workshop.context import event_fact as workshop_event_fact
            from workshop.ui_action import invitation_fact
            from .provider_event_humanizer import _compact_ui_workshop_invite, compact_workshop_event_text
            for row in raw:
                mid = row['message_id']
                etype = row.get('event_type')
                if etype == 'workshop_event':
                    fact = workshop_event_fact(row, compact=True)
                    if not fact:
                        skipped_workshop_ids.add(mid)
                    else:
                        overrides[mid] = compact_workshop_event_text(fact)
                elif etype == 'ui_action:visit_workshop':
                    invite_raw = '[界面快捷邀请] ' + invitation_fact(row.get('content', ''), row.get('timestamp', ''))
                    overrides[mid] = _compact_ui_workshop_invite(invite_raw)
        except (OSError, ValueError, TypeError, sqlite3.Error):
            by_id = {}
            overrides = {}  # Original admitted material is the safe fallback.
            skipped_workshop_ids = set()
        units = _apply_scene_workshop_compaction(
            units, raw_units, by_id, overrides, skipped_workshop_ids, speaker=speaker,
        )
        from .wander_narration import identity, connection
        previous = None
        for index, unit in enumerate(units):
            current = (identity(by_id.get(raw_units[unit.ordinal][0]['message_id'], {}))
                       if unit.kind == 'raw' else None)
            prefix = connection(previous, current)
            if prefix:
                units[index] = _Unit(unit.timestamp, unit.ordinal, unit.kind, prefix + '\n' + unit.text)
            previous = current
    if not units:
        return ""
    raw_count = sum(unit.kind == "raw" for unit in units)
    summary_count = sum(unit.kind in {"summary", "communication_summary"} for unit in units)
    if material.get('reconstruction') == 'daytime':
        return "\n\n".join([f"当前活跃日 {material['active_date']} 的经过：", *(u.text for u in units)])
    coverage = (f"[材料覆盖：来源记录 {raw_count} 条；关闭盒摘要 {summary_count} 段。"
                "上述投影未按长度裁剪。]")
    return "\n\n".join([f"当前活跃日 {material['active_date']} 的盒子材料（按来源时间排序）：",
                         *(unit.text for unit in units), coverage])
