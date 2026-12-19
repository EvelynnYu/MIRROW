"""Read one active day's published boxes, in source order and with current revisions."""
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
from zoneinfo import ZoneInfo

from time_utils import TIMEZONE
from .day_projection import _configured_paths, _connect_read_only, render_k_facing_summary
from .day_settlement_lineage import effective_event_status_sql
from .source_time import instant


def _read(path, day, source, *, include_source_times=False):
    from .day_repair import day_authority_digest
    from .day_source_coverage import inspect_day_source_coverage
    from .repair_batches import effective_batch_ids, latest_repair
    from .scene_planner import planner_for_ingest
    from .source_reviews import stored_views
    from .day_progress import read_progress, supplement
    planner = planner_for_ingest(source, memory_db_path=path)
    plan = planner.plan_active_date(day)
    ns = planner.config.source_namespace
    digest = day_authority_digest(plan)
    coverage = inspect_day_source_coverage(path, plan, source_namespace=ns, authority_digest=digest)
    if coverage.source_changed or not (coverage.repaired_complete or coverage.manifest_complete
                                       or coverage.formal_boxes_complete):
        return None
    with closing(_connect_read_only(path)) as db:
        db.execute('BEGIN')
        repair = latest_repair(db, day, ns)
        if repair and repair['authority_digest'] != digest:
            return None
        batches = effective_batch_ids(db, day, ns)
        if not batches:
            return None
        marks = ','.join('?' for _ in batches)
        rows = db.execute(f"SELECT e.* FROM events e WHERE batch_id IN ({marks}) AND "
                          + effective_event_status_sql('e') + "='active'", batches).fetchall()
        views, sources = stored_views(db, rows, source.db_path)
        progress = read_progress(db, day, source)
        dates = [r[0] for r in db.execute(f'SELECT completed_at FROM encoding_batches WHERE id IN ({marks})', batches)]
        if repair:
            dates.append(repair['created_at'])
        items = []
        seen = set()
        for row in sorted(rows, key=lambda r: (instant(r['reported_at']), r['batch_ordinal'], r['id'])):
            eid = row['id']
            view = views.get(eid, {})
            attrs = view['attributes'] if view else json.loads(row['attributes_json'])
            refs = sources[eid]
            if not refs:
                return None
            summary = render_k_facing_summary(supplement(view.get('summary', row['summary']), [eid], progress, seen))
            topic = render_k_facing_summary(attrs.get('topic') or '')
            times = [r['source_ts'] for r in refs]
            items.append(dict(order=len(items), summary=summary, topic=topic, event_ids=[eid], event_count=1,
                message_ids=[r['message_id'] for r in refs], source_count=len(refs),
                scene_ids=list(dict.fromkeys(r['scene_id'] for r in refs if r['scene_id'])),
                start_ts=min(times, key=instant), end_ts=max(times, key=instant), reported_at=row['reported_at'],
                **({'source_times': tuple(dict.fromkeys(times)), 'session_id': refs[0]['session_id']}
                   if include_source_times else {}),
                user_source_count=sum(r['source_role'] == 'user' for r in refs), importance=row['importance'],
                emotional_weight=abs(row['emotional_weight']), vividness=row['importance'] + abs(row['emotional_weight']) * 1.35))
        return dict(active_date=day, created_at=max(dates, key=instant), items=items) if items else None


def load_day_boxes(active_date, *, authority_source, memory_paths=None, include_source_times=False):
    from .conversation_source import ConversationSourceError
    paths = _configured_paths() if memory_paths is None else memory_paths
    days = []
    for raw in paths:
        path = Path(raw).resolve()
        if not path.is_file():
            continue
        try:
            result = _read(path, active_date, authority_source, include_source_times=include_source_times)
        except (OSError, ValueError, sqlite3.Error, ConversationSourceError):
            continue
        if result:
            days.append(result)
    return max(days, key=lambda x: instant(x['created_at']), default=None)


def box_label(row):
    if row.get('topic'):
        return row['topic']
    # Older boxes have no title. Use their own first clause as a directory entry.
    first = re.split('[。！？；\n]', row['summary'], maxsplit=1)[0] or row['summary']
    return first if len(first) <= 44 else first[:43] + '…'


def _focus(rows, question, scorer, *, period=(), active_date=''):
    from .material_routing import match_day_period, matches_active_period
    if not question or scorer is None or len(rows) < 2:
        return None
    titles = scorer.score(question, [box_label(r) for r in rows])
    leader = max(range(len(rows)), key=titles.__getitem__)
    hours = tuple(period) if period else ((match_day_period(question) or (None, ()))[1])
    if hours:
        choices = [i for i, r in enumerate(rows) if matches_active_period(r['reported_at'], active_date, hours)]
    else:
        choices = list(range(len(rows)))
    if leader not in choices or titles[leader] < .40:
        return None
    details = scorer.score(question, [rows[i]['summary'] for i in choices])
    rank = sorted(zip(choices, details), key=lambda pair: -pair[1])
    if rank[0][0] == leader and (len(rank) == 1 or rank[0][1] >= rank[1][1] + .025):
        return leader
    return None


def focused_day_box(source, paths, day, before, excluded, question, scorer, *, period=(), active_date_only=False):
    projection = load_day_boxes(day, memory_paths=paths, authority_source=source)
    if not projection or instant(projection['created_at']) >= before:
        return ''
    zone = ZoneInfo(TIMEZONE)
    rows = [
        r for r in projection['items']
        if not excluded.intersection(r['message_ids'])
        and (active_date_only or instant(r['reported_at']).astimezone(zone).date().isoformat() == day)
    ]
    match = _focus(rows, question, scorer, period=period, active_date=day)
    return 'event:' + rows[match]['event_ids'][0] if match is not None else ''


def day_materials(day, rows, *, question='', scorer=None, full=False, summary_limit=1800, period=()):
    """One timeline with one place per box. Long days use the published titles."""
    from .material_readers import Material
    if not rows:
        return []
    use_summaries = full or sum(len(r['summary']) + 4 for r in rows) <= summary_limit
    focus = None if use_summaries else _focus(rows, question, scorer, period=period, active_date=day)
    is_dialogue = [int(r.get('user_source_count') or 0) > 0 for r in rows]
    use_dialogue_summaries = (
        not use_summaries
        and any(is_dialogue)
        and not all(is_dialogue)
        and sum(
            (len(r['summary']) if (dialogue or i == focus) else len(box_label(r))) + 4
            for i, (r, dialogue) in enumerate(zip(rows, is_dialogue))
        ) <= summary_limit
    )
    zone = ZoneInfo(TIMEZONE)
    sections = {}
    for i, r in enumerate(rows):
        stamp = instant(r['reported_at']).astimezone(zone)
        if stamp.date().isoformat() > day:
            group = f"{day} 晚间（次日凌晨）"
        else:
            group = stamp.strftime('%Y-%m-%d') + (' 凌晨', ' 上午', ' 下午', ' 晚间')[stamp.hour // 6]
        body = (
            r['summary']
            if (use_summaries or i == focus or (use_dialogue_summaries and is_dialogue[i]))
            else box_label(r)
        )
        sections.setdefault(group, []).append((r, body))
    result = []
    for group, items in sections.items():
        text = group + ' · ' + ' / '.join(body for _, body in items)
        mids = tuple(dict.fromkeys(mid for row, _ in items for mid in row['message_ids']))
        ids = tuple(eid for row, _ in items for eid in row['event_ids'])
        result.append(Material('day', day + '/' + group, text, mids, ids,
                               entries=tuple((r['event_ids'][0], tuple(r['message_ids']), body) for r, body in items)))
    return result
