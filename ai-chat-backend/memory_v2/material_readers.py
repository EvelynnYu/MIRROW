"""Read published day, original-message and occurrence material for a routed turn."""
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import re
from zoneinfo import ZoneInfo

from time_utils import TIMEZONE
from .day_boxes import day_materials, load_day_boxes
from .material_routing import CLOCK
from .source_time import instant


@dataclass(frozen=True)
class Material:
    layer: str
    key: str
    text: str
    message_ids: tuple = ()
    event_ids: tuple = ()
    detail: str = ''
    entries: tuple = ()


def read_day(source, paths, day, *, before, excluded_ids=(), question='', scorer=None, full=False):
    if not day or day >= before.astimezone(ZoneInfo(TIMEZONE)).date().isoformat():
        return []
    projection = load_day_boxes(day, memory_paths=paths, authority_source=source)
    if not projection or instant(projection['created_at']) >= before:
        return []
    items = [row for row in projection['items'] if row['summary']
             and not set(excluded_ids).intersection(row['message_ids'])]
    return day_materials(day, items, question=question, scorer=scorer, full=full)


def read_diary(source, day, before):
    """Return the saved first-person page as it existed at the turn's cutoff."""
    with source._connect() as db:
        row = db.execute("SELECT id, content FROM diary_entries WHERE date=? "
                         "AND julianday(generated_at)<julianday(?) AND trim(content)<>''",
                         (day, before.isoformat())).fetchone()
    return [Material('diary', row['id'], f"{day} · 你当天写下的日记\n{row['content']}")] if row else []


def read_original(service, query, anchor, plan, excluded_ids, *, images_only=False, inline_images=False):
    from behavior_scheduler.recall_original import _quoted, _read_originals
    if anchor is None:
        return []
    clock = CLOCK.search(query)
    terms = _quoted(query)
    explicit_id = re.search(r'#([a-zA-Z0-9_-]+(?:[.:+][a-zA-Z0-9_-]+)*)', query)
    if not (clock or terms or explicit_id):
        return []
    day = plan.date_from if plan.date_from == plan.date_to else ''
    target = None
    if clock and not explicit_id:
        local = instant(anchor.timestamp).astimezone(ZoneInfo(TIMEZONE))
        target = datetime.combine(date.fromisoformat(day) if day else local.date(),
                                  local.time(), tzinfo=local.tzinfo).replace(
            hour=int(clock[1]), minute=int(clock[2]), second=0, microsecond=0)
    hits = _read_originals(anchor.session_id, anchor.message_id, () if explicit_id else terms, target=target,
        mid=explicit_id[1] if explicit_id else '', calendar_day='' if explicit_id else day, limit=3,
        db_path=service.source.db_path, excluded_ids=excluded_ids, images_only=images_only)
    return [Material('original', mid, f"{stamp} {'人类伙伴' if who == 'user' else 'AI'}（#{mid}）"
                     + ('〔附图〕' if photo and not inline_images else '') + '\n' + words, (mid,))
            for mid, stamp, who, words, photo in hits]


def read_published_day(day, *, full=False):
    from .context_shadow import _configured_paths
    from .conversation_source import ConversationSource
    cfg = _configured_paths()
    if not cfg:
        return []
    return read_day(ConversationSource(cfg.authority_path, canonical_sessions_only=True),
                    cfg.memory_paths, day, before=datetime.now(ZoneInfo(TIMEZONE)), full=full)


def read_frequency(service, query, start, end, before_day):
    from habit_radar.frequency import project_formal_behaviors
    end = min(end or before_day, (date.fromisoformat(before_day) - timedelta(days=1)).isoformat())
    start = start or (date.fromisoformat(end) - timedelta(days=6)).isoformat()
    days = service.source.chat.list_active_dates(from_active_date=start,
            before_active_date=(date.fromisoformat(end) + timedelta(days=1)).isoformat())
    if not days:
        return []
    periods = {'早上': range(5, 11), '上午': range(5, 12), '中午': range(11, 14), '下午': range(13, 19),
               '晚上': (*range(18, 24), *range(0, 5)), '那晚': (*range(18, 24), *range(0, 5)),
               '凌晨': range(0, 6)}
    period = next((name for name in periods if name in query), '')
    data = project_formal_behaviors(service.source.chat, service.memory_paths, active_dates=days,
                                    hours=periods.get(period), include_examples=True)
    groups = data['groups']
    if not groups:
        return []
    labels = [('你' if g['subject_id'] == 'k' else '我') + '做过的事：' + g['pattern_key'] for g in groups]
    scores = service.semantic_index.score(query, labels)
    ranked = sorted(zip(scores, groups), key=lambda pair: -pair[0])
    materials = []
    for score, g in ranked[:2]:
        behavior = g['pattern_key']
        if score < max(0.50, ranked[0][0] - 0.025) and behavior not in query:
            continue
        who = 'AI' if g['subject_id'] == 'k' else '人类伙伴'
        window = start if start == end else f"{start} 至 {end}"
        coverage = f"{window}{'的夜间' if period == '那晚' else period}，有完整记录的活跃日共 {len(data['complete_dates'])} 天"
        text = (f"{coverage}。有 {g['recorded_days']} 天记到了{who}的“{behavior}”，"
                f"这些天共记下 {g['recorded_occurrences']} 次发生。")
        multiple = g.get('multiple_occurrence_days', ())
        if multiple:
            text += f"{multiple[0]} 当天有多次{behavior}。"
        example = g.get('shared_example', {})
        if example:
            text += f"其中「{example['topic']}」的 {len(example['event_ids'])} 个盒合计一次。"
        materials.append(Material('frequency', f"{start}/{end}/{period}/{g['subject_id']}/{behavior}",
                                  text, event_ids=tuple(example.get('event_ids', ()))))
    return materials
