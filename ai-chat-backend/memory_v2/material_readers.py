"""Read published day, original-message and occurrence material for a routed turn."""
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re
import sqlite3
from zoneinfo import ZoneInfo

from time_utils import TIMEZONE
from .day_boxes import day_materials, load_day_boxes
from .material_routing import CLOCK

_CLOCK_WORDS = {'零': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4,
                '五': 5, '六': 6, '七': 7, '八': 8, '九': 9, '十': 10}
_TEXT_CLOCK = re.compile(r'(上午|中午|下午|晚上|凌晨|早上)?([零一二两三四五六七八九十\d]{1,3})点'
                         r'([零一二三四五六七八九十\d]{1,3})?分?')


def _number(value):
    if value.isdecimal():
        return int(value)
    if value in _CLOCK_WORDS:
        return _CLOCK_WORDS[value]
    if '十' in value:
        before, _, after = value.partition('十')
        return (10 if not before else _CLOCK_WORDS.get(before, 0) * 10) + _CLOCK_WORDS.get(after, 0)
    return None


def _clock_in_query(text):
    numeric = CLOCK.search(text)
    if numeric:
        return int(numeric[1]), int(numeric[2])
    match = _TEXT_CLOCK.search(text)
    if not match:
        return None
    hour, minute = _number(match[2]), _number(match[3] or '0')
    if hour is None or minute is None or minute > 59:
        return None
    period = match[1]
    if period in ('下午', '晚上') and hour < 12:
        hour += 12
    if period == '凌晨' and hour == 12:
        hour = 0
    return (hour, minute) if hour < 24 else None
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


def read_day(source, paths, day, *, before, excluded_ids=(), question='', scorer=None, full=False, period=()):
    from .material_routing import matches_active_period
    if not day or day >= before.astimezone(ZoneInfo(TIMEZONE)).date().isoformat():
        return []
    projection = load_day_boxes(day, memory_paths=paths, authority_source=source)
    if not projection or instant(projection['created_at']) >= before:
        return []
    items = [row for row in projection['items'] if row['summary']
             and not set(excluded_ids).intersection(row['message_ids'])]
    summary_limit = 1800
    if period:
        scoped = [row for row in items if matches_active_period(row['reported_at'], day, period)]
        if scoped:
            items = scoped
            summary_limit = 3600
    return day_materials(day, items, question=question, scorer=scorer, full=full,
                         summary_limit=summary_limit, period=period)


def read_diary(source, day, before):
    """Return the saved first-person page as it existed at the turn's cutoff."""
    with source._connect() as db:
        row = db.execute("SELECT id, content FROM diary_entries WHERE date=? "
                         "AND julianday(generated_at)<julianday(?) AND trim(content)<>''",
                         (day, before.isoformat())).fetchone()
    return [Material('diary', row['id'], f"{day} · 你当天写下的日记\n{row['content']}")] if row else []


def read_original(service, query, anchor, plan, excluded_ids, *, images_only=False, inline_images=False):
    from behavior_scheduler.recall_original import (
        _quoted,
        _read_originals,
        format_original_group,
        read_originals_with_context,
    )
    if anchor is None:
        return []
    clock = _clock_in_query(query)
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
            hour=clock[0], minute=clock[1], second=0, microsecond=0)
    reader_terms = () if explicit_id else terms
    reader_mid = explicit_id[1] if explicit_id else ''
    calendar_day = '' if explicit_id else day
    if images_only:
        hits = _read_originals(anchor.session_id, anchor.message_id, reader_terms, target=target,
                               mid=reader_mid, calendar_day=calendar_day, limit=3,
                               db_path=service.source.db_path, excluded_ids=excluded_ids, images_only=True)
        return [Material('original', mid, f"{stamp} {'人类伙伴' if who == 'user' else 'K'}（#{mid}）"
                         + ('〔附图〕' if photo and not inline_images else '') + '\n' + words, (mid,))
                for mid, stamp, who, words, photo in hits]

    groups, anchor_hits = read_originals_with_context(
        anchor.session_id,
        anchor.message_id,
        reader_terms,
        target=target,
        mid=reader_mid,
        calendar_day=calendar_day,
        limit=3,
        db_path=service.source.db_path,
        excluded_ids=excluded_ids,
        images_only=False,
        before=2,
        after=2,
    )
    items = []
    for group in groups:
        hit_item = next((entry for entry in group if entry[5]), group[0])
        mid, stamp, who, words, photo, _ = hit_item
        if len(group) == 1:
            body = (f"{stamp} {'人类伙伴' if who == 'user' else 'K'}（#{mid}）"
                    + ('〔附图〕' if photo and not inline_images else '') + '\n' + words)
        else:
            body = format_original_group(group)
        mids = tuple(dict.fromkeys(entry[0] for entry in group))
        items.append(Material('original', mid, body, mids))
    return items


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
        who = 'K' if g['subject_id'] == 'k' else '人类伙伴'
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


_PERIOD_KIND_PRIORITY = {"year": 4, "quarter": 3, "month": 2, "week": 1}
_PERIOD_KIND_LABELS = {
    "year": "年度梳理",
    "quarter": "季度梳理",
    "month": "月度梳理",
    "week": "周度梳理",
}
_SUBJECT_LABELS = {"human": "人类伙伴", "k": "K", "shared": "共同经历"}


def _fetch_message_ids(db: sqlite3.Connection, event_ids: tuple[str, ...]) -> tuple[str, ...]:
    if not event_ids:
        return ()
    mids: list[str] = []
    seen: set[str] = set()
    for offset in range(0, len(event_ids), 400):
        chunk = event_ids[offset : offset + 400]
        placeholders = ",".join("?" for _ in chunk)
        rows = db.execute(
            f"SELECT message_id FROM event_sources WHERE event_id IN ({placeholders}) "
            "ORDER BY event_id, source_order",
            chunk,
        ).fetchall()
        for row in rows:
            mid = str(row["message_id"])
            if mid not in seen:
                seen.add(mid)
                mids.append(mid)
    return tuple(mids)


def read_period(
    memory_paths,
    date_from: str,
    date_to: str,
    *,
    today: str,
    query_text: str = "",
    reference_date: date | None = None,
    time_expressions: tuple[str, ...] = (),
    scorer=None,
    max_chars: int = 1400,
) -> list[Material]:
    """Read source-backed completed period summaries matching a multi-day window."""
    if not memory_paths or not date_from or not date_to or max_chars <= 0:
        return []
    from .material_routing import dated_comparison
    from .period_recall import PeriodRecallIndex

    candidates: list[tuple[Path, sqlite3.Row]] = []
    for raw_path in memory_paths:
        db_path = Path(raw_path)
        if not db_path.is_file():
            continue
        with closing(sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            has_table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='period_summary_versions'"
            ).fetchone()
            if not has_table:
                continue
            rows = db.execute(
                "SELECT v.id AS version_id, v.period_kind, v.period_key, v.date_from, v.date_to "
                "FROM period_summary_versions v "
                "JOIN ("
                "  SELECT namespace, period_kind, date_basis, period_key, MAX(revision) AS revision "
                "  FROM period_summary_versions "
                "  WHERE namespace='mainline' AND date_basis='active_date' "
                "    AND period_kind IN ('week', 'month', 'quarter', 'year') "
                "    AND date_to < ? "
                "  GROUP BY namespace, period_kind, date_basis, period_key"
                ") latest ON latest.namespace=v.namespace AND latest.period_kind=v.period_kind "
                "AND latest.date_basis=v.date_basis AND latest.period_key=v.period_key "
                "AND latest.revision=v.revision",
                (today,),
            ).fetchall()
            for row in rows:
                candidates.append((db_path, row))

    if not candidates:
        return []

    exact = [
        item
        for item in candidates
        if str(item[1]["date_from"]) == date_from and str(item[1]["date_to"]) == date_to
    ]
    if exact:
        exact.sort(
            key=lambda item: (
                -_PERIOD_KIND_PRIORITY.get(str(item[1]["period_kind"]), 0),
                str(item[1]["period_key"]),
            )
        )
        chosen = [exact[0]]
    else:
        contained = [
            item
            for item in candidates
            if str(item[1]["date_from"]) >= date_from and str(item[1]["date_to"]) <= date_to
        ]
        if not contained:
            return []
        max_priority = max(
            _PERIOD_KIND_PRIORITY.get(str(item[1]["period_kind"]), 0)
            for item in contained
        )
        coarsest = [
            item
            for item in contained
            if _PERIOD_KIND_PRIORITY.get(str(item[1]["period_kind"]), 0) == max_priority
        ]
        coarsest.sort(
            key=lambda item: (str(item[1]["date_to"]), str(item[1]["period_key"])),
            reverse=True,
        )
        chosen = sorted(
            coarsest[:3],
            key=lambda item: (str(item[1]["date_from"]), str(item[1]["period_key"])),
        )

    raw_items: list[dict] = []
    by_db: dict[Path, list[sqlite3.Row]] = {}
    for db_path, version_row in chosen:
        by_db.setdefault(db_path, []).append(version_row)

    for db_path, version_rows in by_db.items():
        with closing(sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            for vrow in version_rows:
                item_rows = db.execute(
                    "SELECT id, item_order, item_kind, summary, importance, confidence, attributes_json "
                    "FROM period_summary_items WHERE period_summary_id=? ORDER BY item_order",
                    (vrow["version_id"],),
                ).fetchall()
                for row in item_rows:
                    summary = str(row["summary"] or "").strip()
                    if not summary:
                        continue
                    subject = "shared"
                    try:
                        attrs = json.loads(row["attributes_json"] or "{}")
                        if isinstance(attrs, dict) and attrs.get("subject") in _SUBJECT_LABELS:
                            subject = str(attrs["subject"])
                    except (TypeError, ValueError):
                        pass
                    event_ids = PeriodRecallIndex._event_ids_for_item(db, str(row["id"]))
                    message_ids = _fetch_message_ids(db, event_ids)
                    raw_items.append(
                        {
                            "period_kind": str(vrow["period_kind"]),
                            "period_key": str(vrow["period_key"]),
                            "date_from": str(vrow["date_from"]),
                            "date_to": str(vrow["date_to"]),
                            "item_order": int(row["item_order"]),
                            "subject": subject,
                            "summary": summary,
                            "importance": float(row["importance"] if row["importance"] is not None else 0.5),
                            "event_ids": event_ids,
                            "message_ids": message_ids,
                        }
                    )

    if not raw_items:
        return []

    stripped = query_text or ""
    for expr in time_expressions:
        stripped = stripped.replace(expr, "")
    stripped = stripped.strip(" ，,。？?！!~～")
    human_only = "我" in stripped and "你" not in stripped and "我们" not in stripped
    k_only = "你" in stripped and "我" not in stripped and "我们" not in stripped

    def _subject_boost(subj: str) -> float:
        if human_only:
            return 0.08 if subj == "human" else (0.03 if subj == "shared" else 0.0)
        if k_only:
            return 0.08 if subj == "k" else (0.03 if subj == "shared" else 0.0)
        return 0.0

    def _subject_tiebreak(subj: str) -> int:
        if human_only:
            return {"human": 0, "shared": 1, "k": 2}[subj]
        if k_only:
            return {"k": 0, "shared": 1, "human": 2}[subj]
        return {"human": 0, "k": 1, "shared": 2}[subj]

    semantic_scores: list[float] | None = None
    if query_text and scorer is not None:
        comparison, named = dated_comparison(
            query_text,
            reference_date or date.today(),
            time_expressions=time_expressions,
        )
        compare_query = (named or comparison).strip() or query_text
        passages = [f"{_SUBJECT_LABELS[item['subject']]} {item['summary']}" for item in raw_items]
        try:
            values = list(scorer.score(compare_query, passages))
            if len(values) == len(raw_items):
                semantic_scores = [float(v) for v in values]
        except (RuntimeError, ValueError, OSError):
            semantic_scores = None

    for idx, item in enumerate(raw_items):
        base = semantic_scores[idx] if semantic_scores is not None else item["importance"]
        item["score"] = base + _subject_boost(item["subject"])

    groups: dict[tuple[str, str, str, str, str], list[dict]] = {}
    for item in raw_items:
        gkey = (
            item["period_kind"],
            item["period_key"],
            item["date_from"],
            item["date_to"],
            item["subject"],
        )
        groups.setdefault(gkey, []).append(item)

    ordered_groups = []
    for gkey, items in groups.items():
        items.sort(key=lambda row: (-row["score"], row["item_order"]))
        ordered_groups.append((items[0]["score"], gkey, items))
    ordered_groups.sort(
        key=lambda entry: (-entry[0], entry[1][2], _subject_tiebreak(entry[1][4]))
    )

    materials: list[Material] = []
    used_chars = 0
    for _, (period_kind, period_key, p_from, p_to, subject), items in ordered_groups:
        separator = 2 if materials else 0
        kind_label = _PERIOD_KIND_LABELS.get(period_kind, period_kind)
        header = f"{period_key} {kind_label}（{p_from}~{p_to}）· {_SUBJECT_LABELS[subject]}"
        lines = [header]
        block_len = len(header)
        included_eids: list[str] = []
        seen_eids: set[str] = set()
        included_mids: list[str] = []
        seen_mids: set[str] = set()
        for item in items:
            bullet = f"- {item['summary']}"
            added_len = 1 + len(bullet)
            if used_chars + separator + block_len + added_len > max_chars:
                continue
            lines.append(bullet)
            block_len += added_len
            for eid in item["event_ids"]:
                if eid not in seen_eids:
                    seen_eids.add(eid)
                    included_eids.append(eid)
            for mid in item["message_ids"]:
                if mid not in seen_mids:
                    seen_mids.add(mid)
                    included_mids.append(mid)
        if len(lines) == 1:
            continue
        body = "\n".join(lines)
        used_chars += separator + len(body)
        materials.append(
            Material(
                "period",
                f"period:{period_kind}:{period_key}:{subject}",
                body,
                tuple(included_mids),
                tuple(included_eids),
            )
        )
    return materials
