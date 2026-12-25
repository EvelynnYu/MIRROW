"""Daily recovery points and a rolling pre-change copy of each affected database."""
from contextlib import contextmanager
from datetime import datetime, timedelta
import json
import csv
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import tempfile
import subprocess
import time
import uuid

from backup_files import BackupError, backup_lock, plain_path, tree_files, verify_files, remove_candidate, digest
from backup_sources import sources, media_sources, DATABASE_SUFFIXES
from backup_legacy import read_legacy, RUNTIME_NAME
from sqlite_backup import backup_sqlite

MANIFEST = 'backup_manifest.json'
PRODUCER = 'mirrow_backup'
NAME = re.compile(r'(daily|prechange)_(\d{4}-\d{2}-\d{2})_(\d{6})_([0-9a-f]{32})')
PENDING = '.pending_unified_'
LOCK = '.daily_backup.lock'  # Retain the existing scheduled-job lock during the transition.
DEFAULT_ROOT = Path('MIRROW_backup')
PRECHANGE = 'prechange_latest'
DAILY_RETENTION_DAYS = 3
MEDIA_MIRROR = 'media_mirror'
MEDIA_MANIFEST = 'media_mirror_manifest.json'
MEDIA_DELETE_GRACE_DAYS = 7
OPERATION_KINDS = {'world_retry', 'other_preview'}


def _prune_artifacts(root, kind, now):
    candidates, failures = [], []
    for path in root.iterdir():
        if not path.name.startswith(kind + '_') or not path.is_dir():
            continue
        marker = path / '.backup_lifecycle.json'
        if not marker.exists():
            continue  # Historical artifacts need the one-time review.
        try:
            plain_path(marker)
            data = json.loads(marker.read_text(encoding='utf-8'))
            if data.get('producer') == 'mirrow_operation_artifacts' and data.get('name') == path.name and data.get('kind') == kind:
                started = datetime.fromisoformat(data['started_at'])
                if started.tzinfo is not None:
                    raise BackupError('invalid_artifact_time')
                candidates.append((started, path))
        except (BackupError, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            failures.append(dict(path=str(path), reason=type(exc).__name__))
    for index, (started, path) in enumerate(sorted(candidates, reverse=True)):
        if started <= now and (index >= 2 or now-started > timedelta(hours=48)):
            try:
                remove_candidate(root, path)
            except (BackupError, OSError) as exc:
                failures.append(dict(path=str(path), reason=type(exc).__name__))
    return failures


@contextmanager
def operation_artifacts(root, kind):
    """Bound existing domain rollback/diagnostic layouts without changing their consumers."""
    if kind not in OPERATION_KINDS:
        raise ValueError('Unknown operation artifact kind')
    root = plain_path(root)
    root.mkdir(parents=True, exist_ok=True)
    with backup_lock(root, '.' + kind + '.lock'):
        now = datetime.now()
        _prune_artifacts(root, kind, now)
        target = root / f'{kind}_{now:%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:8]}'
        target.mkdir()
        _private_directory(target)
        data = dict(producer='mirrow_operation_artifacts', kind=kind, name=target.name, started_at=now.isoformat())
        (target / '.backup_lifecycle.json').write_text(json.dumps(data), encoding='utf-8')
        try:
            yield target
        finally:
            _prune_artifacts(root, kind, datetime.now())


def clean_operation_artifacts(repo):
    root = plain_path(Path(repo) / 'ai-chat-backend/backups')
    if not root.exists():
        return []
    failures = []
    for kind in OPERATION_KINDS:
        try:
            with backup_lock(root, '.' + kind + '.lock'):
                failures += _prune_artifacts(root, kind, datetime.now())
        except BackupError as exc:
            if str(exc) != 'backup_busy':
                failures.append(dict(path=str(root), reason=str(exc)))
    return failures


def _private_directory(path):
    """Local snapshots contain credentials; do not inherit C-drive read permissions."""
    if os.name == 'nt':
        identity = subprocess.run(['whoami', '/user', '/fo', 'csv', '/nh'], check=True, capture_output=True)
        # Only the ASCII SID is used; localized account names need not match Python's locale.
        sid = next(csv.reader(identity.stdout.decode('utf-8', errors='replace').strip().splitlines()))[-1]
        subprocess.run(['icacls', str(path), '/inheritance:r', '/grant:r',
                        f'*{sid}:(OI)(CI)F', '*S-1-5-18:(OI)(CI)F', '*S-1-5-32-544:(OI)(CI)F'],
                       check=True, capture_output=True)
    else:
        path.chmod(0o700)


def _signature(directory):
    return tuple((name, (directory / name).stat().st_size,
                  (directory / name).stat().st_mtime_ns)
                 for name in sorted(tree_files(directory)))


def verified(root, directory):
    root, directory = plain_path(root), plain_path(directory)
    match = NAME.fullmatch(directory.name)
    if directory.parent != root or not (match or RUNTIME_NAME.fullmatch(directory.name)) or not directory.is_dir():
        raise BackupError('unmanaged_snapshot')
    data = json.loads((plain_path(directory / MANIFEST)).read_text(encoding='utf-8'))
    if isinstance(data, dict) and data.get('format_version') in {1, 2}:
        item = read_legacy(directory, data, match)
        item['signature'] = _signature(directory)
        return item
    if (not isinstance(data, dict) or data.get('producer') != PRODUCER or type(data.get('format_version')) is not int
            or data['format_version'] != 3 or data.get('status') != 'complete'
            or data.get('kind') != match[1] or data.get('backup_name') != directory.name
            or data.get('snapshot_id') != match[4]
            or data.get('database_consistency') != 'sqlite_online_backup'
            or data.get('cross_source_atomic') is not False):
        raise BackupError('unverified_manifest')
    if (not isinstance(data.get('present_sources'), list)
            or not all(isinstance(name, str) for name in data['present_sources'])
            or not isinstance(data.get('absent_sources'), list)
            or not all(isinstance(name, str) for name in data['absent_sources'])
            or (match[1] == 'prechange' and not isinstance(data.get('operation'), str))):
        raise BackupError('unverified_source_catalog')
    stamp = datetime.strptime(match[2] + match[3], '%Y-%m-%d%H%M%S')
    completed = datetime.fromisoformat(data['completed_at'])
    if completed.tzinfo is not None or completed < stamp:
        raise BackupError('invalid_completion_time')
    _, size = verify_files(directory, data)
    return dict(path=directory, stamp=stamp, completed=completed, kind=match[1],
                operation=data.get('operation'), size=size, signature=_signature(directory))


def _scan(root, now):
    valid, failures = [], []
    for path in root.iterdir():
        if not (NAME.fullmatch(path.name) or RUNTIME_NAME.fullmatch(path.name)):
            continue  # Unknown/manual packages require the one-time migration audit.
        try:
            item = verified(root, path)
            if item['completed'] > now:
                raise BackupError('future_snapshot')
            valid.append(item)
        except (BackupError, OSError, ValueError, KeyError, TypeError) as exc:
            failures.append(dict(path=str(path), reason=str(exc) if isinstance(exc, BackupError) else type(exc).__name__))
    return valid, failures


def _rotate(root, valid, now, current=None):
    """Consume this run's verification results once, then check identity before removal."""
    cutoff = now.date() - timedelta(days=DAILY_RETENTION_DAYS - 1)
    days, short = set(), 0
    keep, remove = [], []
    def scope_rank(item):
        return {'daily_v1': 1, 'runtime_v2': 2}.get(item.get('legacy'), 3)
    valid = sorted(valid, key=lambda item: (item['path'] == current, item['stamp'].date(), scope_rank(item), item['completed'], item['path'].name), reverse=True)
    # Never discard the last good daily recovery point, even if a machine was off for >7 days.
    daily = [item for item in valid if item['kind'] == 'daily']
    full = [item['path'] for item in sorted(daily, key=lambda i: (scope_rank(i), i['completed']), reverse=True)]
    last_daily = next(iter(full), next((item['path'] for item in valid if item['kind'] == 'daily'), None))
    for item in valid:
        if item['kind'] == 'daily':
            date = item['stamp'].date()
            # Old partial daily copies preserve complementary book/agent-memory history until expiry.
            slot = (date, item.get('legacy') == 'daily_v1')
            retain = item['path'] == last_daily or (date >= cutoff and slot not in days)
            if retain:
                days.add(slot)
        else:
            retain = item['path'] == current or (short < 2 and item['stamp'] >= now - timedelta(hours=48))
            if retain:
                short += 1
        (keep if retain else remove).append(item)
    failures, released, removed = [], 0, []
    anchor = next((item for item in keep if item['path'] == last_daily), None)
    if anchor and remove:
        try:
            if _signature(anchor['path']) != anchor['signature']:
                raise BackupError('recovery_anchor_changed')
        except (BackupError, OSError):
            return valid, dict(removed=0, removed_paths=[], released_bytes=0,
                               failures=[dict(path=str(anchor['path']), reason='recovery_anchor_changed')])
    for item in remove:
        try:
            if _signature(item['path']) != item['signature']:
                raise BackupError('changed_snapshot')
            remove_candidate(root, item['path'])
            released += item['size']
            removed.append(str(item['path']))
        except (BackupError, OSError) as exc:
            failures.append(dict(path=str(item['path']), reason=type(exc).__name__))
            keep.append(item)
    return keep, dict(removed=len(removed), removed_paths=removed, released_bytes=released, failures=failures)


def _pending_cleanup(root, now):
    failures = []
    for path in root.iterdir():
        if path.name.startswith(PENDING):
            try:
                if now.timestamp() - path.stat().st_mtime > 24 * 3600:
                    remove_candidate(root, path)
            except (BackupError, OSError) as exc:
                failures.append(dict(path=str(path), reason=type(exc).__name__))
    return failures


def _backup_changed_databases(repo, root, databases):
    """Publish each SQLite file independently, preserving its project-relative path."""
    repo = plain_path(repo)
    destination = plain_path(root / PRECHANGE)
    if not databases:
        raise BackupError('specify_affected_databases')
    selected = {}
    for database in databases:
        source = plain_path(repo / database)
        if (not source.is_relative_to(repo) or source.is_relative_to(root)
                or source.suffix.lower() not in DATABASE_SUFFIXES or not source.is_file()):
            raise BackupError('invalid_prechange_database')
        selected[source] = plain_path(destination / source.relative_to(repo))
    destination.mkdir(exist_ok=True)
    _private_directory(destination)
    size = 0
    for source, target in selected.items():
        # An interrupted writer can leave its private temporary file. The shared
        # lock excludes a live writer and the published database has a different name.
        for temporary in target.parent.glob(f'.{target.name}.*.tmp'):
            if re.fullmatch(rf'\.{re.escape(target.name)}\.[0-9a-f]{{32}}\.tmp', temporary.name):
                plain_path(temporary).unlink()
        backup_sqlite(source, target)
        size += target.stat().st_size
    return dict(path=str(destination), databases=[str(p) for p in selected.values()],
                total_bytes=size, failures=[])


def _sync_media_mirror(repo, root, now):
    """Maintain one incremental mirror of static media with delayed deletion."""
    files, present, absent = media_sources(repo)
    mirror = plain_path(root / MEDIA_MIRROR)
    if not files and not mirror.exists():
        return dict(path=str(mirror), total_files=0, total_bytes=0, copied_files=0,
                    copied_bytes=0, reused_files=0, pruned_files=0, pending_prune_files=0)
    mirror.mkdir(exist_ok=True)
    _private_directory(mirror)
    manifest_path = plain_path(mirror / MEDIA_MANIFEST)
    prev_by_path = {}
    if manifest_path.is_file():
        prev_data = json.loads(manifest_path.read_text(encoding='utf-8'))
        prev_present = prev_data.get('present_sources', [])
        prev_absent = prev_data.get('absent_sources', [])
        if (set(prev_present + prev_absent) == set(present + absent)
                and (set(prev_present) - set(present))):
            raise BackupError('previous_media_source_unavailable')
        for entry in prev_data.get('files', []):
            if isinstance(entry, dict) and isinstance(entry.get('path'), str):
                prev_by_path[entry['path']] = entry

    new_entries = []
    total_bytes = copied_files = copied_bytes = reused_files = pruned_files = pending_prune_files = 0
    for source, relative, _ in files:
        source = plain_path(source)
        st = source.stat()
        target = plain_path(mirror / relative)
        if not target.is_relative_to(mirror):
            raise BackupError('invalid_file_path')
        prev = prev_by_path.get(relative)
        reused = False
        if (prev is not None and prev.get('missing_since') is None
                and isinstance(prev.get('sha256'), str) and len(prev['sha256']) == 64
                and target.is_file()):
            target_st = target.stat()
            if (target_st.st_size == st.st_size == prev.get('bytes')
                    and prev.get('source_mtime_ns') == st.st_mtime_ns
                    and prev.get('target_mtime_ns') == target_st.st_mtime_ns):
                new_entries.append(dict(
                    path=relative, bytes=target_st.st_size,
                    source_mtime_ns=st.st_mtime_ns, target_mtime_ns=target_st.st_mtime_ns,
                    sha256=prev['sha256'],
                ))
                total_bytes += target_st.st_size
                reused_files += 1
                reused = True
        if not reused:
            target.parent.mkdir(parents=True, exist_ok=True)
            for temporary in target.parent.glob(f'.{target.name}.*.tmp'):
                if re.fullmatch(rf'\.{re.escape(target.name)}\.[0-9a-f]{{32}}\.tmp', temporary.name):
                    plain_path(temporary).unlink()
            temporary = target.parent / f'.{target.name}.{uuid.uuid4().hex}.tmp'
            try:
                shutil.copy2(source, temporary)
                sha = digest(temporary)
                tmp_st = temporary.stat()
                temporary.replace(target)
            finally:
                if temporary.exists():
                    temporary.unlink()
            new_entries.append(dict(
                path=relative, bytes=tmp_st.st_size,
                source_mtime_ns=st.st_mtime_ns, target_mtime_ns=tmp_st.st_mtime_ns,
                sha256=sha,
            ))
            total_bytes += tmp_st.st_size
            copied_files += 1
            copied_bytes += tmp_st.st_size

    current_paths = {entry['path'] for entry in new_entries}
    for relative, prev in sorted(prev_by_path.items()):
        if relative in current_paths:
            continue
        target = plain_path(mirror / relative)
        if not target.is_relative_to(mirror):
            raise BackupError('invalid_file_path')
        if not target.is_file():
            continue
        missing_since = prev.get('missing_since')
        missed_at = None
        if isinstance(missing_since, str):
            try:
                parsed = datetime.fromisoformat(missing_since)
                if parsed.tzinfo is None:
                    missed_at = parsed
            except ValueError:
                missed_at = None
        if missed_at is not None and now - missed_at > timedelta(days=MEDIA_DELETE_GRACE_DAYS):
            target.unlink()
            parent = target.parent
            while parent != mirror and parent.is_relative_to(mirror):
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent
            pruned_files += 1
            continue
        target_st = target.stat()
        new_entries.append(dict(
            path=relative, bytes=target_st.st_size,
            source_mtime_ns=prev.get('source_mtime_ns'), target_mtime_ns=target_st.st_mtime_ns,
            sha256=prev.get('sha256'), missing_since=missing_since or now.isoformat(),
        ))
        total_bytes += target_st.st_size
        pending_prune_files += 1

    manifest_data = dict(
        producer='mirrow_media_mirror', format_version=1,
        updated_at=now.isoformat(), present_sources=present, absent_sources=absent,
        file_count=len(new_entries), total_bytes=total_bytes, files=new_entries,
    )
    for temporary in mirror.glob(f'.{MEDIA_MANIFEST}.*.tmp'):
        if re.fullmatch(rf'\.{re.escape(MEDIA_MANIFEST)}\.[0-9a-f]{{32}}\.tmp', temporary.name):
            plain_path(temporary).unlink()
    temporary_manifest = mirror / f'.{MEDIA_MANIFEST}.{uuid.uuid4().hex}.tmp'
    try:
        temporary_manifest.write_text(json.dumps(manifest_data, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary_manifest.replace(manifest_path)
    finally:
        if temporary_manifest.exists():
            temporary_manifest.unlink()
    return dict(
        path=str(mirror), total_files=len(new_entries), total_bytes=total_bytes,
        copied_files=copied_files, copied_bytes=copied_bytes, reused_files=reused_files,
        pruned_files=pruned_files, pending_prune_files=pending_prune_files,
    )


def _create_daily_locked(repo, root, memory, now):
    pending_failures = _pending_cleanup(root, now)
    valid, scan_failures = _scan(root, now)
    valid, before = _rotate(root, valid, now)
    files, present, absent = sources(repo, memory)
    if not files:
        raise BackupError('no_source_files')
    # Previously present source roots cannot silently disappear on a broken mount/path.
    prior = next((i for i in valid if i['kind'] == 'daily'), None)
    if prior and not prior.get('legacy'):
        prior_data = json.loads((prior['path'] / MANIFEST).read_text(encoding='utf-8'))
        missing = set(prior_data['present_sources']) - set(present)
        same_catalog = set(prior_data['present_sources'] + prior_data['absent_sources']) == set(present + absent)
        if same_catalog and missing:
            raise BackupError('previous_source_unavailable')
    identity = uuid.uuid4().hex
    name = f'daily_{now:%Y-%m-%d_%H%M%S}_{identity}'
    final = root / name
    pending = Path(tempfile.mkdtemp(prefix=PENDING, dir=root))
    start = time.monotonic()
    try:
        _private_directory(pending)
        entries = []
        for source, relative, file_kind in files:
            source = plain_path(source)
            target = pending / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if file_kind == 'sqlite':
                backup_sqlite(source, target)
            else:
                shutil.copy2(source, target)
            # Settings and canonical session JSON are execution-critical structured files.
            if relative == 'repo/ai-chat-backend/settings.json' or (str(Path(relative).parent).replace('\\', '/') == 'repo/ai-chat-backend/sessions' and target.suffix == '.json'):
                json.loads(target.read_text(encoding='utf-8-sig'))
            entries.append(dict(path=relative, bytes=target.stat().st_size, sha256=digest(target)))
        manifest = dict(producer=PRODUCER, format_version=3, status='complete', kind='daily',
                        snapshot_id=identity, backup_name=name, operation=None,
                        started_at=now.isoformat(), completed_at=(now + timedelta(seconds=time.monotonic()-start)).isoformat(),
                        present_sources=present, absent_sources=absent, files=entries,
                        file_count=len(entries), total_bytes=sum(e['bytes'] for e in entries),
                        database_consistency='sqlite_online_backup', cross_source_atomic=False,
                        media_mirror=MEDIA_MIRROR)
        (pending / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
        verify_files(pending, manifest)
        pending.rename(final)
    finally:
        if pending.exists():
            remove_candidate(root, pending)
    item = dict(path=final, stamp=now.replace(microsecond=0), completed=datetime.fromisoformat(manifest['completed_at']),
                kind='daily', operation=None, size=manifest['total_bytes'], signature=_signature(final))
    _, after = _rotate(root, valid + [item], now, final)
    media_result = _sync_media_mirror(repo, root, now)
    return dict(path=str(final), total_bytes=item['size'], reused=False,
                removed=before['removed']+after['removed'], removed_paths=before['removed_paths']+after['removed_paths'],
                released_bytes=before['released_bytes']+after['released_bytes'],
                failures=pending_failures+scan_failures+before['failures']+after['failures'],
                media_mirror=media_result)


def create_backup(repo, root, memory, *, kind='daily', operation=None, databases=None, now=None):
    if kind not in {'daily', 'prechange'} or (kind == 'daily' and databases):
        raise ValueError('Explicit database selection is for pre-change backups')
    root = plain_path(root)
    root.mkdir(parents=True, exist_ok=True)
    with backup_lock(root, LOCK):
        if kind == 'prechange':
            return _backup_changed_databases(repo, root, databases)
        artifact_failures = clean_operation_artifacts(repo)
        result = _create_daily_locked(repo, root, memory, now or datetime.now())
        result['failures'] += artifact_failures
        return result


@contextmanager
def before_change(repo, root, memory, operation, *, databases=None):
    """Hold the same lock through the data operation so its recovery point cannot expire."""
    if not operation:
        raise ValueError('A unique operation identity is required')
    root = plain_path(root)
    root.mkdir(parents=True, exist_ok=True)
    with backup_lock(root, LOCK):
        result = _backup_changed_databases(repo, root, databases)
        yield result['path']


def rotate_backups(root, *, now=None):
    root = plain_path(root)
    root.mkdir(parents=True, exist_ok=True)
    with backup_lock(root, LOCK):
        now = now or datetime.now()
        pending_failures = _pending_cleanup(root, now)
        valid, failures = _scan(root, now)
        _, result = _rotate(root, valid, now)
        result['failures'] += pending_failures + failures
        return result


def restore_backup(directory, target):
    """Recover into a new private directory only; never overwrite a running installation."""
    directory, target = plain_path(directory), plain_path(target)
    root = directory.parent
    if target.exists() or target.is_relative_to(root):
        raise BackupError('restore_target_must_be_new_and_outside_backup_root')
    with backup_lock(root, LOCK):
        if directory.name == PRECHANGE:
            files = sorted(name for name in tree_files(directory)
                           if Path(name).suffix.lower() in DATABASE_SUFFIXES)
            if not files:
                raise BackupError('invalid_prechange_collection')
            output = target / 'repo'
        else:
            item = verified(root, directory)
            if item.get('legacy'):
                raise BackupError('legacy_snapshot_keeps_original_restore_layout')
            data = json.loads((directory / MANIFEST).read_text(encoding='utf-8'))
            files = [entry['path'] for entry in data['files']]
            output = target
        target.mkdir(parents=True)
        _private_directory(target)
        for name in files:
            dest = output / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(directory / name, dest)
        if directory.name != PRECHANGE:
            shutil.copy2(directory / MANIFEST, target / MANIFEST)
            verify_files(target, data)
        media_files = 0
        if directory.name != PRECHANGE and data.get('media_mirror') == MEDIA_MIRROR:
            mirror = plain_path(root / MEDIA_MIRROR)
            mirror_manifest = plain_path(mirror / MEDIA_MANIFEST)
            if mirror_manifest.is_file():
                media_data = json.loads(mirror_manifest.read_text(encoding='utf-8'))
                if (not isinstance(media_data, dict) or media_data.get('producer') != 'mirrow_media_mirror'
                        or not isinstance(media_data.get('files'), list)):
                    raise BackupError('unverified_media_manifest')
                for entry in media_data['files']:
                    if not isinstance(entry, dict) or entry.get('missing_since') is not None:
                        continue
                    name = entry.get('path')
                    if not isinstance(name, str) or '\\' in name or ':' in name:
                        raise BackupError('invalid_file_path')
                    parts = PurePosixPath(name)
                    if parts.is_absolute() or name != parts.as_posix() or '..' in parts.parts or not parts.parts:
                        raise BackupError('invalid_file_path')
                    src_media = plain_path(mirror / name)
                    if (not src_media.is_relative_to(mirror) or not src_media.is_file()
                            or src_media.stat().st_size != entry.get('bytes')
                            or digest(src_media) != entry.get('sha256')):
                        raise BackupError('changed_media_snapshot')
                    dest = plain_path(output / name)
                    if not dest.is_relative_to(output):
                        raise BackupError('invalid_file_path')
                    if not dest.exists():
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src_media, dest)
                        media_files += 1
        databases = 0
        for name in files:
            path = output / name
            if path.suffix.lower() in DATABASE_SUFFIXES:
                db = sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True)
                try:
                    if db.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                        raise BackupError('restored_database_check_failed')
                finally:
                    db.close()
                databases += 1
    result = dict(target=str(target), files=len(files), databases=databases, verified=True)
    if media_files:
        result['media_files'] = media_files
    return result
