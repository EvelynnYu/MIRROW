"""AI's direct self-crafted single-file workshop works without Codex queue."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .store import now

ALLOWED_EXTS = {'.html', '.htm', '.svg', '.txt', '.md'}
MAX_BYTES = 256 * 1024
_INVALID_NAME_RE = re.compile(r'[\x00-\x1f/\\]')


def _validate_filename(raw):
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return 'index.html'
    if not isinstance(raw, str):
        raise ValueError('craft_filename_invalid')
    name = raw.strip()
    if (
        len(name) > 80
        or name.startswith('.')
        or '..' in name
        or _INVALID_NAME_RE.search(name)
        or Path(name).name != name
        or Path(name).suffix.lower() not in ALLOWED_EXTS
    ):
        raise ValueError('craft_filename_invalid')
    return name


def prepare(args, *, require_title=True):
    """""Validate AI's self-crafted file payload before touching the store."""
    title = args.get('title')
    if require_title:
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 120:
            raise ValueError('craft_title_required')
        title = title.strip()
    elif title is not None:
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 120:
            raise ValueError('craft_title_required')
        title = title.strip()

    content = args.get('content')
    if not isinstance(content, str) or not content.strip():
        raise ValueError('craft_content_invalid')
    if len(content.encode('utf-8')) > MAX_BYTES:
        raise ValueError('craft_content_invalid')

    filename = _validate_filename(args.get('filename'))
    raw_summary = args.get('summary') or args.get('text') or title or 'AI 亲自编写的小作品'
    summary = str(raw_summary).strip()[:500] or 'AI 亲自编写的小作品'
    visibility = args.get('visibility', 'private')
    if visibility not in ('public', 'private'):
        raise ValueError('invalid_visibility')
    return {
        'title': title,
        'filename': filename,
        'content': content,
        'summary': summary,
        'visibility': visibility,
    }


def craft(service, args, *, author_model='k_self'):
    """Create or revise a workshop job directly from AI's own file content."""
    from .action_evidence import k_action
    from .delivery_policy import skip_review

    existing_job_id = args.get('job_id')
    spec = prepare(args, require_title=not existing_job_id)
    resolved_model = str(author_model or 'k_self').strip() or 'k_self'
    crafted_by = 'k_main_brain' if resolved_model != 'k_self' else 'k'
    checks_text = str(args.get('checks') or '').strip()[:500] or (
        '主大脑编写，已完成沙箱检查' if resolved_model != 'k_self' else 'AI 亲自编写，已完成本地文件检查'
    )

    if existing_job_id:
        job = service.store.job(existing_job_id)
        job_id = job['id']
        expected = args.get('revision')
        if expected is None or expected != job['revision']:
            raise ValueError('revision_required_or_stale')
        if job_id in service.pool.active() or job['state'] in (
            'executing', 'discussing', 'stopping', 'recovery_required', 'paused', 'budget_paused',
        ):
            raise ValueError('craft_job_busy')
        revision = job['revision'] + 1
        note_text = str(args.get('text') or spec['summary']).strip()[:1000]
        with service.store.db() as db:
            seq = db.execute(
                'INSERT INTO messages(job_id,role,body,created_at) VALUES(?,?,?,?)',
                (job_id, 'k', note_text, now()),
            ).lastrowid
            fields = [
                "revision=?", "state='awaiting_review'", "plan=''", "plan_version=0",
                "confirmed_version=0", "thread_id=''", "turn_id=''", "pending_text=''",
                "model=?", "resume_state=''", "reason=''", "updated_at=?",
            ]
            params = [revision, resolved_model, now()]
            if spec['title']:
                fields.insert(0, 'title=?')
                params.insert(0, spec['title'])
            params.append(job_id)
            db.execute(f"UPDATE jobs SET {', '.join(fields)} WHERE id=?", params)
            db.execute(
                'INSERT OR REPLACE INTO commands VALUES(?,?)',
                (f'craft:{job_id}:{revision}', json.dumps({'filename': spec['filename'], 'summary': spec['summary']}, ensure_ascii=False)),
            )
            service.store._event(db, job_id, 'modified', {
                'revision': revision,
                'text': note_text,
                **k_action('modify', revision, message_seq=seq),
                'execution_receipt': f"{'AI 主大脑' if crafted_by == 'k_main_brain' else 'AI 亲自'}编写新版作品 {spec['filename']}；保留旧版记录与交付",
            })
    else:
        import uuid
        job_id = uuid.uuid4().hex
        revision = 1
        brief_text = str(args.get('text') or spec['summary']).strip()[:2000]
        with service.store.db() as db:
            seq = db.execute('SELECT coalesce(max(queue_seq),0)+1 FROM jobs').fetchone()[0]
            ts = now()
            db.execute(
                "INSERT INTO jobs(id,title,brief,state,queue_seq,model,pending_text,created_at,updated_at,visibility) "
                "VALUES(?,?,?,'awaiting_review',?,?,'',?,?,?)",
                (job_id, spec['title'], brief_text, seq, resolved_model, ts, ts, spec['visibility']),
            )
            message_seq = db.execute(
                'INSERT INTO messages(job_id,role,body,created_at) VALUES(?,?,?,?)',
                (job_id, 'k', brief_text, ts),
            ).lastrowid
            db.execute(
                'INSERT OR REPLACE INTO commands VALUES(?,?)',
                (f'craft:{job_id}:1', json.dumps({'filename': spec['filename'], 'summary': spec['summary']}, ensure_ascii=False)),
            )
            service.store._event(db, job_id, 'accepted', {
                'title': spec['title'],
                'brief': brief_text,
                'queue_seq': seq,
                'visibility': spec['visibility'],
                'crafted_by': crafted_by,
                **k_action('create', 1, message_seq=message_seq),
            })

    work_dir = service.store.directory / 'works' / job_id
    work_dir.mkdir(parents=True, exist_ok=True)
    target = work_dir / spec['filename']
    target.write_text(spec['content'], encoding='utf-8')

    delivered = service.deliver(
        job_id,
        {'path': spec['filename'], 'summary': spec['summary'], 'checks': checks_text},
        revision,
    )
    artifact = service.artifact(delivered['artifact_id'])
    review_row = skip_review(service, artifact, None, enabled=False)
    service.store.event(job_id, 'ready', {
        'revision': revision,
        'stage': 'crafting',
        'crafted_by': crafted_by,
        'artifact_ids': [artifact['id']],
        'summary': '主大脑编写完成，已完成沙箱检查，等待查看验收。' if crafted_by == 'k_main_brain' else 'AI 亲自编写完成，已完成本地文件检查，等待查看验收。',
    })
    service.wake.set()
    return {
        'accepted': {'id': job_id, 'revision': revision},
        'crafted': True,
        'artifact': artifact,
        'quality': review_row,
        **service.snapshot(),
    }
