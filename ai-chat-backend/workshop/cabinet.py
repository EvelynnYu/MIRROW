"""Human's explicit cabinet entries and visible works; reads never count visits."""
import json

from .store import now


def install(store):
    with store.db() as db:
        db.executescript('''
            CREATE TABLE IF NOT EXISTS cabinet_visits (
                id TEXT PRIMARY KEY, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS cabinet_views (
                visit_id TEXT NOT NULL, artifact_id TEXT NOT NULL,
                created_at TEXT NOT NULL, accepted_seq INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(visit_id,artifact_id));
        ''')
        if 'accepted_seq' not in {row['name'] for row in db.execute('PRAGMA table_info(cabinet_views)')}:
            db.execute('ALTER TABLE cabinet_views ADD COLUMN accepted_seq INTEGER NOT NULL DEFAULT 0')
        if 'source' not in {row['name'] for row in db.execute('PRAGMA table_info(cabinet_views)')}:
            db.execute("ALTER TABLE cabinet_views ADD COLUMN source TEXT NOT NULL DEFAULT 'cabinet'")


def summary(store):
    with store.db() as db:
        row = db.execute('SELECT count(*) AS visit_count,max(created_at) AS last_visited_at FROM cabinet_visits').fetchone()
        unread = db.execute("SELECT count(*) FROM receipts WHERE kind='cabinet_visited' AND consumed=0").fetchone()[0]
    return {**dict(row), 'unread_visits': unread, 'source': '人类伙伴主动进入作品柜的已保存记录；浏览次数不表示喜欢或验收'}


def view_stats(db, artifact_id):
    return dict(db.execute(
        "SELECT count(*) AS view_count, max(created_at) AS last_viewed_at, "
        "coalesce(sum(CASE WHEN source='chat' THEN 1 ELSE 0 END), 0) AS chat_open_count, "
        "coalesce(sum(CASE WHEN source!='chat' THEN 1 ELSE 0 END), 0) AS cabinet_view_count "
        "FROM cabinet_views WHERE artifact_id=?", (artifact_id,),
    ).fetchone())


def archived_ids(store):
    """Completed rooms belong to history; Human's visits are a separate fact."""
    with store.db() as db:
        return {row['id'] for row in db.execute("SELECT id FROM jobs WHERE deleted=0 AND state='accepted'")}


def record_visit(store, request_id, artifact_ids=None):
    if not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
        raise ValueError('invalid_visit_id')
    if artifact_ids is None:
        artifact_ids = []
    if not isinstance(artifact_ids, list) or len(artifact_ids) > 50 or any(not isinstance(v, str) for v in artifact_ids):
        raise ValueError('invalid_artifact_ids')
    with store.db() as db:
        # Validate before creating an entry: human UI has no access to private works.
        for artifact_id in set(artifact_ids):
            if not db.execute("SELECT 1 FROM artifacts a JOIN jobs j ON j.id=a.job_id WHERE a.id=? AND j.deleted=0 AND j.visibility='public'", (artifact_id,)).fetchone():
                raise KeyError('work_not_available')
        timestamp = now()
        inserted = db.execute('INSERT OR IGNORE INTO cabinet_visits VALUES(?,?)', (request_id,timestamp)).rowcount
        if inserted:
            count = db.execute('SELECT count(*) FROM cabinet_visits').fetchone()[0]
            store._event(db, '', 'cabinet_visited', {'source':'human', 'visit_id':request_id,
                'visit_count':count, 'visited_at':timestamp,
                'summary':f'人类伙伴来参观作品柜了，这是第 {count} 次；参观时间 {timestamp}。浏览记录不代表验收或喜欢。'})
        for artifact_id in set(artifact_ids):
            receipt = db.execute("SELECT r.seq,r.body,j.state FROM receipts r JOIN jobs j ON j.id=r.job_id "
                "JOIN artifacts a ON a.job_id=j.id WHERE a.id=? AND r.kind='accepted_work' ORDER BY r.seq DESC LIMIT 1", (artifact_id,)).fetchone()
            accepted_seq = receipt['seq'] if receipt and receipt['state']=='accepted' and json.loads(receipt['body']).get('artifact_id')==artifact_id else 0
            db.execute('INSERT OR IGNORE INTO cabinet_views(visit_id,artifact_id,created_at,accepted_seq,source) VALUES(?,?,?,?,?)',
                       (request_id,artifact_id,timestamp,accepted_seq,'cabinet'))
    return {'visit_id':request_id, 'new_visit':bool(inserted), **summary(store)}


def record_artifact_open(store, artifact_id, request_id, *, source='chat'):
    """Record opening/playing an artifact from chat or cabinet without inflating cabinet_visits."""
    if not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
        raise ValueError('invalid_open_id')
    if source not in ('chat', 'cabinet'):
        raise ValueError('invalid_open_source')
    with store.db() as db:
        row = db.execute(
            "SELECT a.job_id,a.revision,a.name,j.title FROM artifacts a JOIN jobs j ON j.id=a.job_id "
            "WHERE a.id=? AND j.deleted=0 AND j.visibility='public'",
            (artifact_id,),
        ).fetchone()
        if not row:
            raise KeyError('work_not_available')
        receipt = db.execute(
            "SELECT r.seq,r.body,j.state FROM receipts r JOIN jobs j ON j.id=r.job_id "
            "JOIN artifacts a ON a.job_id=j.id WHERE a.id=? AND r.kind='accepted_work' ORDER BY r.seq DESC LIMIT 1",
            (artifact_id,),
        ).fetchone()
        accepted_seq = receipt['seq'] if receipt and receipt['state'] == 'accepted' and json.loads(receipt['body']).get('artifact_id') == artifact_id else 0
        timestamp = now()
        visit_key = f'{source}:{request_id}'
        inserted = db.execute(
            'INSERT OR IGNORE INTO cabinet_views(visit_id,artifact_id,created_at,accepted_seq,source) VALUES(?,?,?,?,?)',
            (visit_key, artifact_id, timestamp, accepted_seq, source),
        ).rowcount
        stats = view_stats(db, artifact_id)
        if inserted:
            where = '聊天窗' if source == 'chat' else '作品柜'
            store._event(db, '', 'work_opened', {
                'source': source,
                'artifact_id': artifact_id,
                'job_id': row['job_id'],
                'title': row['title'],
                'revision': row['revision'],
                'name': row['name'],
                'open_count': stats['view_count'],
                'opened_at': timestamp,
                'summary': f"人类伙伴在{where}打开了《{row['title']}》v{row['revision']}（累计第 {stats['view_count']} 次）。",
            })
    return {'artifact_id': artifact_id, 'new_open': bool(inserted), **stats}


def recent_opens(store, *, hours=48, limit=5):
    """Return recent public artifact open aggregates within the given hour window."""
    from datetime import datetime, timedelta
    cutoff = (datetime.now() - timedelta(hours=max(1, int(hours)))).isoformat(timespec='seconds')
    limit = max(1, min(20, int(limit)))
    with store.db() as db:
        rows = db.execute(
            "SELECT v.artifact_id, a.job_id, j.title, a.revision, a.name, max(v.created_at) AS last_opened_at "
            "FROM cabinet_views v JOIN artifacts a ON a.id=v.artifact_id JOIN jobs j ON j.id=a.job_id "
            "WHERE j.deleted=0 AND j.visibility='public' AND v.created_at >= ? "
            "GROUP BY v.artifact_id ORDER BY last_opened_at DESC, v.artifact_id DESC LIMIT ?",
            (cutoff, limit),
        ).fetchall()
        results = []
        for row in rows:
            item = dict(row)
            latest_src = db.execute(
                "SELECT source FROM cabinet_views WHERE artifact_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (item['artifact_id'],),
            ).fetchone()
            item['last_source'] = latest_src['source'] if latest_src else 'cabinet'
            item.update(view_stats(db, item['artifact_id']))
            results.append(item)
        return results


def private_archives(store, offset=0):
    """Human-visible archive markers, independent of artifacts and AI's active queue."""
    offset = max(0, int(offset))
    with store.db() as db:
        where = "deleted=0 AND state='accepted' AND visibility='private'"
        total = db.execute('SELECT count(*) FROM jobs WHERE '+where).fetchone()[0]
        rows = [dict(row) for row in db.execute(
            'SELECT id,created_at,updated_at,'
            "(SELECT max(created_at) FROM receipts r WHERE r.job_id=jobs.id AND r.kind='accepted_work') AS accepted_at "
            'FROM jobs WHERE '+where+' ORDER BY updated_at DESC,id DESC LIMIT 50 OFFSET ?', (offset,))]
    return {'jobs':[{**row, 'state':'accepted', 'visibility':'private'} for row in rows],
            'total':total, 'offset':offset, 'has_more':offset+len(rows)<total}


def notification(receipt):
    return {'receipt_id':receipt['id'], 'job_id':'', 'title':'作品柜', 'visibility':'public',
            'kind':receipt['kind'], 'timestamp':receipt['created_at'], **receipt['body']}
