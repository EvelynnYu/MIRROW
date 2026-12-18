"""Rebuildable bookshelf windows over the current chronological history projection."""
from contextlib import closing
from dataclasses import dataclass, field
import hashlib
import json
import logging
from pathlib import Path
import sqlite3
from threading import Lock
import zlib

from .bookshelf_search import SearchDocument, _normalized, _windows_for_clean_rows, sanitize_archive_text

logger = logging.getLogger(__name__)
# Change this for changes to sanitizing or packing. Event-adapter changes are
# detected from their actual output, including facts resolved from other domains.
FORMAT = 'conversation-windows-v1'


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def _fingerprint(rows):
    parts = [(r.get('id'), r.get('message_id'), r.get('timestamp'), r.get('role'), r.get('content')) for r in rows]
    return hashlib.sha256(FORMAT.encode() + _json(parts)).hexdigest()


@dataclass
class WindowGroup:
    fingerprint: str
    clean_texts: dict
    documents: list
    normalized_messages: str = field(init=False)
    last_exclusion: str = ''
    filtered: list = field(default_factory=list)

    def __post_init__(self):
        self.normalized_messages = '\0'.join(_normalized(text) for text in self.clean_texts.values())

    def dump(self):
        return zlib.compress(_json([self.clean_texts, [[doc.id, doc.text, doc.date, doc.session_id, doc.metadata] for doc in self.documents]]), level=1)

    @classmethod
    def load(cls, signature, payload):
        texts, docs = json.loads(zlib.decompress(payload))
        return cls(signature, texts, [SearchDocument(doc_id, 'conversation', text, day, session,
                                                    'conversation_window', meta)
                                      for doc_id, text, day, session, meta in docs])


def _prepare(rows, previous):
    texts = {}
    cleaned = []
    for row in rows:
        raw = str(row.get('content') or '')
        key = hashlib.sha256(raw.encode('utf-8')).hexdigest()
        if key not in texts:
            texts[key] = previous[key] if key in previous else sanitize_archive_text(raw, limit=None)
        cleaned.append({**row, 'content': texts[key]})
    return texts, cleaned


class ConversationWindowCache:
    def __init__(self, path):
        self.path = Path(path)
        self.groups = {}
        self._loaded = False
        self._lock = Lock()

    def _restore(self):
        if self.path.is_file():
            try:
                with closing(sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
                    for day, session, signature, packed in db.execute(
                            'SELECT day, session, signature, payload FROM window_groups'):
                        try:
                            self.groups[day, session] = WindowGroup.load(signature, packed)
                        except (ValueError, TypeError, AttributeError, zlib.error):
                            continue
            except sqlite3.Error as exc:
                logger.info('Bookshelf window cache read unavailable: %s', type(exc).__name__)
        self._loaded = True

    def _save(self, changed, removed):
        if not changed and not removed:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
                db.execute('CREATE TABLE IF NOT EXISTS window_groups (day TEXT, session TEXT, '
                           'signature TEXT NOT NULL, payload BLOB NOT NULL, PRIMARY KEY(day, session))')
                db.executemany('DELETE FROM window_groups WHERE day=? AND session=?', removed)
                db.executemany('INSERT OR REPLACE INTO window_groups VALUES (?,?,?,?)',
                               ((day, session, group.fingerprint, group.dump())
                                for (day, session), group in changed.items()))
        except (sqlite3.Error, OSError) as exc:
            logger.info('Bookshelf window cache write unavailable: %s', type(exc).__name__)

    def canonical_ids(self):
        with self._lock:
            return {doc.id for group in self.groups.values() for doc in group.documents}

    def documents(self, projected_rows, excluded):
        buckets = {}
        for row in projected_rows:
            key = (str(row.get('active_date') or ''), str(row.get('session_id') or ''))
            buckets.setdefault(key, []).append(row)
        with self._lock:
            if not self._loaded:
                self._restore()
            result, changed = [], {}
            for key, items in buckets.items():
                signature = _fingerprint(items)
                group = self.groups.get(key)
                cleaned = None
                if group is None or signature != group.fingerprint:
                    texts, cleaned = _prepare(items, group.clean_texts if group else {})
                    group = WindowGroup(signature, texts, _windows_for_clean_rows(cleaned))
                    self.groups[key] = changed[key] = group
                if excluded and excluded in group.normalized_messages:
                    if group.last_exclusion != excluded:
                        if cleaned is None:
                            _, cleaned = _prepare(items, group.clean_texts)
                        group.filtered = _windows_for_clean_rows(cleaned, excluded=excluded)
                        group.last_exclusion = excluded
                    result.extend(group.filtered)
                else:
                    result.extend(group.documents)
            removed = self.groups.keys() - buckets.keys()
            for key in removed:
                del self.groups[key]
            self._save(changed, removed)
            return result

