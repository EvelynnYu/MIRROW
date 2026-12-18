"""Incremental semantic layouts and vectors. Existing NPZ archives seed the cache."""
from contextlib import closing
import json
import logging
from pathlib import Path
import sqlite3
from zipfile import BadZipFile

logger = logging.getLogger(__name__)


class BookshelfVectorCache:
    def __init__(self, legacy_path, path):
        self.legacy_path = Path(legacy_path)
        self.path = Path(path)
        self.vectors = {}
        self.layouts = {}
        self._loaded = False
        self._new_vectors = {}
        self._new_layouts = {}
        self._disk_vectors = set()
        self._removed_vectors = set()
        self._removed_layouts = set()

    def load(self):
        if self._loaded:
            return
        import numpy as np
        if self.legacy_path.is_file():
            try:
                with np.load(self.legacy_path, allow_pickle=False) as saved:
                    ids, hashes, vectors = saved['ids'], saved['hashes'], saved['vectors']
                    if len(ids) == len(hashes) == len(vectors) and vectors.ndim == 2:
                        self.vectors.update((str(i), (str(h), v)) for i, h, v in zip(ids, hashes, vectors)
                                            if True)
            except (OSError, ValueError, KeyError, EOFError, BadZipFile) as exc:
                logger.info('Bookshelf legacy vectors unavailable: %s', type(exc).__name__)
        if self.path.exists():
            try:
                with closing(sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
                    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if 'passage_vectors' in tables:
                        for key, checksum, blob in db.execute('SELECT id, checksum, vector FROM passage_vectors'):
                            self.vectors[key] = (checksum, np.frombuffer(blob, dtype='<f4'))
                            self._disk_vectors.add(key)
                    if 'passage_layouts' in tables:
                        for key, checksum, profile, ends in db.execute('SELECT * FROM passage_layouts'):
                            self.layouts[key] = (checksum, profile, tuple(json.loads(ends)))
            except (sqlite3.Error, TypeError, ValueError) as exc:
                logger.info('Bookshelf incremental vectors unavailable: %s', type(exc).__name__)
        self._loaded = True

    def discard_missing(self, current_ids, sources):
        """Only reconcile source partitions that the archive actually supplied."""
        if not sources:
            return
        self.load()
        for key in list(self.layouts):
            if key.partition(':')[0] in sources and key not in current_ids:
                del self.layouts[key]
                self._new_layouts.pop(key, None)
                self._removed_layouts.add(key)
        for key in list(self.vectors):
            owner, sep, _ = key.rpartition(':semantic:')
            if sep and owner.partition(':')[0] in sources and owner not in current_ids:
                del self.vectors[key]
                self._new_vectors.pop(key, None)
                if key in self._disk_vectors:
                    self._removed_vectors.add(key)
        if self._removed_vectors or self._removed_layouts:
            self._flush()

    def passages(self, doc, splitter, profile):
        local = True
        layout = self.layouts.get(doc.id) if local else None
        if layout and layout[:2] == (doc.content_hash, profile):
            ends = layout[2]
            if ends and ends[-1] == len(doc.text) and all(0 <= a < b for a, b in zip((0, *ends[:-1]), ends)):
                return [(doc.text[start:end], start) for start, end in zip((0, *ends[:-1]), ends)]
        parts = splitter.windows(doc.text) if splitter else (doc.text,)
        result, ends, offset = [], [], 0
        for part in parts:
            result.append((part, offset))
            offset += len(part)
            ends.append(offset)
        if local and splitter:
            if layout:
                for i in range(len(ends), len(layout[2])):
                    key = f'{doc.id}:semantic:{i}'
                    self.vectors.pop(key, None)
                    self._new_vectors.pop(key, None)
                    if key in self._disk_vectors:
                        self._removed_vectors.add(key)
            self.layouts[doc.id] = self._new_layouts[doc.id] = (doc.content_hash, profile, tuple(ends))
        return result

    def matrix(self, documents, embedder):
        import numpy as np

        self.load()
        vectors, missing = [], []
        for i, doc in enumerate(documents):
            old = self.vectors.get(doc.id) if True else None
            reused = old[1] if old and old[0] == doc.content_hash else None
            vectors.append(reused)
            if reused is None:
                missing.append(i)
        if missing:
            encoded = np.asarray(embedder.embed_texts([documents[i].text for i in missing], batch_size=32),
                                 dtype='<f4')
            if encoded.ndim != 2 or len(encoded) != len(missing) or not np.isfinite(encoded).all():
                raise ValueError('invalid bookshelf passage vectors')
            for i, vector in zip(missing, encoded):
                doc = documents[i]
                vectors[i] = vector
                if True:
                    self.vectors[doc.id] = self._new_vectors[doc.id] = (doc.content_hash, vector)
        matrix = np.asarray(vectors, dtype=np.float32)
        self._flush()
        return matrix / np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-8)

    def _flush(self):
        if not (self._new_vectors or self._new_layouts or self._removed_vectors or self._removed_layouts):
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
                db.execute('CREATE TABLE IF NOT EXISTS passage_vectors (id TEXT PRIMARY KEY, checksum TEXT, vector BLOB)')
                db.execute('CREATE TABLE IF NOT EXISTS passage_layouts (id TEXT PRIMARY KEY, checksum TEXT, profile TEXT, ends TEXT)')
                db.executemany('DELETE FROM passage_vectors WHERE id=?', ((key,) for key in self._removed_vectors))
                db.executemany('DELETE FROM passage_layouts WHERE id=?', ((key,) for key in self._removed_layouts))
                db.executemany('INSERT OR REPLACE INTO passage_vectors VALUES (?,?,?)',
                               ((k, h, v.tobytes()) for k, (h, v) in self._new_vectors.items()))
                db.executemany('INSERT OR REPLACE INTO passage_layouts VALUES (?,?,?,?)',
                               ((k, h, p, json.dumps(e)) for k, (h, p, e) in self._new_layouts.items()))
        except (OSError, sqlite3.Error) as exc:
            logger.info('Bookshelf vector cache write unavailable: %s', type(exc).__name__)
            return
        self._disk_vectors.difference_update(self._removed_vectors)
        self._disk_vectors.update(self._new_vectors)
        self._removed_vectors.clear()
        self._removed_layouts.clear()
        self._new_vectors.clear()
        self._new_layouts.clear()

