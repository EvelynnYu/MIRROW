"""Archive facts and undecided dispositions, derived without synthetic actions."""

SOURCE = '当前已验收保密工单与本人分享回执；不读取房间正文'
SCOPE = '已完成、尚未分享的保密收藏；pending_count 是尚未选择分享或收藏的待办，已明确收藏的不再提醒'
WHERE = """j.deleted=0 AND j.state='accepted' AND j.visibility='private'
    AND NOT EXISTS (SELECT 1 FROM receipts r WHERE r.job_id=j.id
        AND r.kind='artifact_shared' AND json_extract(r.body,'$.source')='k'
        AND json_extract(r.body,'$.revision')=j.revision)"""
UNDECIDED = """EXISTS (SELECT 1 FROM receipts a WHERE a.job_id=j.id
    AND a.kind='accepted_work' AND json_extract(a.body,'$.revision')=j.revision)
    AND NOT EXISTS (SELECT 1 FROM receipts d WHERE d.job_id=j.id
        AND d.kind='completion_decided' AND json_extract(d.body,'$.revision')=j.revision
        AND json_extract(d.body,'$.disposition') IN ('share','keep','keep_private'))"""


def pending(store):
    """AI-only identities; callers choose what to project outside the room."""
    with store.db() as db:
        return [dict(row) for row in db.execute(
            'SELECT j.id,j.revision FROM jobs j WHERE '+WHERE+' AND '+UNDECIDED+
            ' ORDER BY j.queue_seq,j.id')]


def inventory(store, *, audience='k', offset=0, limit=20):
    offset = max(0, int(offset))
    limit = max(1, min(50, int(limit)))
    with store.db() as db:
        total = db.execute('SELECT count(*) FROM jobs j WHERE '+WHERE).fetchone()[0]
        pending_count = db.execute('SELECT count(*) FROM jobs j WHERE '+WHERE+' AND '+UNDECIDED).fetchone()[0]
        result = {'total':total, 'pending_count':pending_count, 'source':SOURCE, 'scope':SCOPE}
        if audience != 'k':
            return result
        rows = [dict(row) for row in db.execute(
            'SELECT j.id,j.title,j.revision,j.state,j.visibility,j.created_at,('+UNDECIDED+') AS disposition_pending,'
            "(SELECT max(r.created_at) FROM receipts r WHERE r.job_id=j.id AND r.kind='accepted_work' "
            "AND json_extract(r.body,'$.revision')=j.revision) AS accepted_at "
            'FROM jobs j WHERE '+WHERE+
            ' ORDER BY coalesce(accepted_at,j.updated_at) DESC,j.id DESC LIMIT ? OFFSET ?', (limit,offset))]
    for row in rows:
        row['sharing_status'] = 'not_shared'
        row['disposition_pending'] = bool(row['disposition_pending'])
    return {**result, 'items':rows, 'offset':offset,
            'has_more':offset+len(rows)<total,
            'next_offset':offset+len(rows) if offset+len(rows)<total else None}
