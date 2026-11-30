"""Shared, read-only book validity and candidate selection. No model calls."""
from datetime import datetime
from pathlib import Path
from collections.abc import Mapping
from zoneinfo import ZoneInfo

LOCAL_TIME = ZoneInfo('Asia/Shanghai')


def field(entry, key, default=None):
    return entry.get(key, default) if isinstance(entry, Mapping) else getattr(entry, key, default)


def expiry_time(value):
    parsed = datetime.fromisoformat(str(value))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=LOCAL_TIME)


def effective(entry, now=None):
    if field(entry, 'state', 'active') != 'active':
        return False
    expires = field(entry, 'expires_at', '')
    if not expires:
        return True
    try:
        current = now or datetime.now(LOCAL_TIME)
        if current.tzinfo is None:
            current = current.replace(tzinfo=LOCAL_TIME)
        return current < expiry_time(expires)
    except (ValueError, TypeError):
        return False


def directory_stamp(directory):
    """Observe edits/deletes/restores across processes without reading book bodies.

    This is a local-file cache key, not a replacement for content revisions/CAS.
    Checking actual files also covers writers which do not send notifications.
    """
    root = Path(directory).resolve()
    rows = []
    for path in sorted(root.rglob('*.md')):
        if path.resolve().is_relative_to(root):
            stat = path.stat()
            rows.append((path.relative_to(root).as_posix(), stat.st_mtime_ns,
                         stat.st_ctime_ns, stat.st_size))
    return tuple(rows)


def ranked_candidates(lexical, semantic, *, limit):
    """Fuse ranked lanes; one keyword hit cannot disable semantic candidates.

    Rank fusion does not equate substring counts with cosine similarities.
    Scores are navigation weights, never factual confidence.
    """
    lanes = (sorted(lexical, key=lambda key: (-lexical[key], key)), list(semantic))
    scores = {}
    first_seen = {}
    for lane in lanes:
        for rank, key in enumerate(dict.fromkeys(lane), 1):
            first_seen.setdefault(key, len(first_seen))
            scores[key] = scores.get(key, 0.0) + 1 / (60 + rank)
    return sorted(scores, key=lambda key: (-scores[key], first_seen[key]))[:limit]
