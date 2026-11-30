"""Find an experience by AI's recorded feeling, then check its original source."""
from collections import defaultdict
from contextlib import closing
from pathlib import Path
import sqlite3

from affect.memory_echo import MemoryFeelingSource
from affect.memory_history import read_memory_history
from .formal_box_policy import VERSION
from .source_reviews import read_raw_rows
from .source_validation import SourceChanged, nodes_and_proofs, validate_sources


def _cues(path, before, start, end):
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        # Calendar days only bound the shortlist. The final filter uses the
        # event's logical day, including chat carried past midnight.
        return db.execute("""WITH eligible AS (
            SELECT t.transition_id, r.source_type, r.source_id, t.reason,
                   json_extract(t.after_json,'$.label') AS label,
                   json_extract(t.after_json,'$.initial_intensity') AS intensity, t.rowid AS ordinal,
                   row_number() OVER (PARTITION BY substr(r.occurred_at,1,10)
                                      ORDER BY t.rowid DESC) AS day_rank FROM affect_transitions t
            CROSS JOIN json_each(t.source_refs_json) j
            CROSS JOIN affect_source_revisions r ON r.source_id=json_extract(j.value,'$.source_id')
              AND r.source_type=json_extract(j.value,'$.source_type')
              AND r.source_revision=json_extract(j.value,'$.source_revision')
            WHERE t.owner='k_self' AND t.status='accepted' AND t.source_invalidated=0
              AND t.operation IN ('add','reinforce','reappraise') AND r.status='active'
              AND r.owner='k' AND r.source_type IN ('conversation_message','wander_settlement')
              AND json_extract(j.value,'$.relation')='self_report'
              AND date(r.occurred_at, '+8 hours') BETWEEN ? AND date(?, '+1 day')
              AND julianday(t.created_at) < julianday(?, '+1 day')
            ) SELECT * FROM eligible ORDER BY day_rank, ordinal DESC LIMIT 240
        """, (start or '0001-01-01', end or before, before)).fetchall()


def routed_affect(service, query, *, before_date, date_from='', date_to='', excluded_ids=(), before=None,
                  implicit=False):
    path = Path(service.source.db_path).resolve().parent / 'affect.db'
    cues = _cues(path, before_date, date_from, date_to)
    if not cues or service.semantic_index is None:
        return []
    nominees = [(('activity_event_' if r['source_type'] == 'wander_settlement' else '') + r['source_id'], r)
                for r in cues]
    if not nominees:
        return []
    owners = defaultdict(dict)
    wanted = {mid for mid, _ in nominees}
    for doc in service.index.load_documents():
        if doc.source_layer != 'event' or len(doc.event_ids) != 1 or doc.active_date_to >= before_date:
            continue
        if (date_from and doc.active_date_from < date_from) or (date_to and doc.active_date_to > date_to):
            continue
        if not doc.event_nodes or doc.event_nodes[0].summary_contract != VERSION:
            continue
        for mid in wanted.intersection(doc.source_message_ids):
            owners[mid][doc.event_ids[0]] = doc

    from .repair_batches import effective_batch_ids
    from .source_time import instant
    aligned = [(mid, cue, next(iter(owners[mid].values()))) for mid, cue in nominees
               if mid not in excluded_ids and len(owners[mid]) == 1]
    if not aligned:
        return []
    feelings = service.semantic_index.score(query, [f"{c['label'] or ''} · {c['reason']}" for _, c, _ in aligned])
    episodes = service.semantic_index.score(query, [doc.semantic_text for _, _, doc in aligned])
    ranked = []
    emphatic = not implicit and any(term in query for term in ('最难忘', '最深', '最强烈'))
    for (mid, cue, doc), feeling, episode in zip(aligned, feelings, episodes, strict=True):
        if implicit and (feeling < .56 or episode < .42):
            continue
        named = any(len(term) >= 3 and term.casefold() in query.casefold() for term in doc.keywords)
        # A named experience can identify a feeling whose own description
        # never repeated its title. General feeling questions can use the mark alone.
        score = max(feeling, .65 * episode + .35 * feeling) + (.12 if named else 0.)
        if emphatic and score >= .47:
            score += .035 * min(1., max(0., float(cue['intensity'] or 0.)))
        ranked.append((score, mid, cue, doc))
    ranked.sort(key=lambda row: -row[0])
    best = [row for row in ranked[:24] if row[0] >= max(.47, ranked[0][0] - .065)]
    raw = read_raw_rows(service.source.db_path, tuple({mid for _, mid, _, _ in best}))
    found = {}
    for _, mid, cue, doc in best:
        if mid not in raw:
            continue
        eid = doc.event_ids[0]
        if eid in found or set(excluded_ids).intersection(doc.source_message_ids):
            continue
        try:
            _, proofs = nodes_and_proofs(service, doc)
            validate_sources(service, doc, proofs)
        except SourceChanged:
            continue
        valid = False
        for memory in service.memory_paths:
            with closing(sqlite3.connect(memory.as_uri() + '?mode=ro', uri=True)) as db:
                db.row_factory = sqlite3.Row
                row = db.execute('SELECT batch_id FROM events WHERE id=?', (eid,)).fetchone()
                if row and row['batch_id'] in effective_batch_ids(db, doc.active_date_from):
                    valid = True
                    break
        if not valid:
            continue
        src = MemoryFeelingSource(eid, doc.active_date_from, cue['source_type'], cue['source_id'], raw[mid]['content'])
        marks = read_memory_history(path, (src,))['by_event'].get(eid, [])
        mark = next((m for m in marks if m['transition_id'] == cue['transition_id'] and
                     (before is None or instant(m['recorded_at']) < before)), None)
        if mark and (mark['label'] or mark['reason']):
            from affect.service import _renderer_text
            feeling = _renderer_text('，'.join(filter(None, (mark['label'], mark['reason']))), 320)
            if not feeling:
                continue
            detail = f"你当时记下的感受：{feeling}"
            found[eid] = {'text': f"{doc.active_date_from} · {doc.event_nodes[0].summary}\n{detail}", 'detail': detail,
                          'event_id': eid, 'message_ids': doc.source_message_ids}
        if len(found) == (1 if implicit else 3):
            break
    return list(found.values())
