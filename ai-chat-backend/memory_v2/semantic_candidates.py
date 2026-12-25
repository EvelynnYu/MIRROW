"""Rebuildable semantic candidates for Memory V2 recall.

Embeddings are a derived search cache, never a memory authority.  The index
stores stable document keys, text digests and normalized vectors, but no source
text.  A hybrid selector reserves bounded space for both lexical precision and
semantic paraphrase recovery; failure of the optional semantic path leaves the
FTS shortlist usable.
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any, Protocol, Sequence

from .multi_source_recall import RecallCandidateSelector
from .recall import EventRecallIndex, RecallDocument, RecallQuery


_SCHEMA_VERSION = "memory-v2-recall-semantic-v2-passages"


class SemanticIndexNotReadyError(RuntimeError):
    """A read-only semantic cache does not match the current read model."""


class TextEmbedder(Protocol):
    def embed_text(self, text: str) -> Any: ...

    def embed_texts(self, texts: list[str], batch_size: int = 32) -> Any: ...


class QueryInstructionEmbedder:
    """Keep passage text unchanged while prefixing retrieval queries."""

    def __init__(self, embedder: TextEmbedder, instruction: str):
        if not instruction.strip():
            raise ValueError("query instruction must not be empty")
        self.embedder = embedder
        self.instruction = instruction

    def embed_text(self, text: str) -> Any:
        return self.embedder.embed_text(text)

    def embed_texts(self, texts: list[str], batch_size: int = 32) -> Any:
        return self.embedder.embed_texts(texts, batch_size=batch_size)

    def embed_query(self, text: str) -> Any:
        return self.embedder.embed_text(f"{self.instruction}{text}")


def _document_key(document: RecallDocument) -> str:
    return f"{document.source_layer}\x1f{document.document_id}"


def _text_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _normalised_vector(value: Any):
    import numpy as np

    vector = np.asarray(value, dtype=np.float32).reshape(-1)
    if not vector.size or not np.isfinite(vector).all():
        raise ValueError("embedding vector must be finite and non-empty")
    norm = float(np.linalg.norm(vector))
    if norm <= 1e-8:
        raise ValueError("embedding vector must not be zero")
    return vector / norm


def _normalised_passages(value):
    import numpy as np
    matrix = np.asarray(value, dtype=np.float32)
    if matrix.ndim == 1:
        matrix = matrix.reshape(1, -1)
    if matrix.ndim != 2 or not matrix.shape[0]:
        raise ValueError("embedding passages must be a non-empty matrix")
    return np.stack([_normalised_vector(row) for row in matrix])


def _similarity(passages, query):
    return float((passages @ query.T).max())


def _prepare_vectors_for_scoring(vectors: Sequence[Any]):
    """Pack single- and multi-passage vectors into contiguous matrices for fast BLAS matmul."""
    import numpy as np

    if not vectors:
        return None
    first_dim = int(vectors[0].shape[1])
    if all(vec.shape == (1, first_dim) for vec in vectors):
        return (True, np.concatenate(vectors, axis=0), None, (), len(vectors), first_dim)

    single_indices: list[int] = []
    single_rows: list[Any] = []
    multi_indices: list[int] = []
    multi_rows: list[Any] = []
    multi_starts: list[int] = []
    multi_offset = 0
    for index, vec in enumerate(vectors):
        if vec.shape == (1, first_dim):
            single_indices.append(index)
            single_rows.append(vec)
        else:
            multi_indices.append(index)
            multi_starts.append(multi_offset)
            multi_rows.append(vec)
            multi_offset += int(vec.shape[0])
    single_matrix = np.concatenate(single_rows, axis=0) if single_rows else None
    multi_packed = (
        (
            np.concatenate(multi_rows, axis=0),
            np.asarray(multi_starts, dtype=np.intp),
            multi_indices,
        )
        if multi_rows
        else ()
    )
    return (False, single_matrix, single_indices, multi_packed, len(vectors), first_dim)


def _score_prepared(prepared: Any, query_vector: Any) -> list[float]:
    import numpy as np

    if prepared is None:
        return []
    uniform_single, single_matrix, single_indices, multi_packed, total_len, _dim = prepared
    if uniform_single:
        scores = single_matrix @ query_vector.T
        if query_vector.shape[0] == 1:
            return scores[:, 0].tolist()
        return scores.max(axis=1).tolist()

    output = [0.0] * total_len
    if single_matrix is not None:
        scores = single_matrix @ query_vector.T
        batch_vals = scores[:, 0].tolist() if query_vector.shape[0] == 1 else scores.max(axis=1).tolist()
        for idx, val in zip(single_indices, batch_vals):
            output[idx] = val
    if multi_packed:
        multi_matrix, multi_starts, multi_indices = multi_packed
        scores = multi_matrix @ query_vector.T
        row_max = scores[:, 0] if query_vector.shape[0] == 1 else scores.max(axis=1)
        doc_max = np.maximum.reduceat(row_max, multi_starts).tolist()
        for idx, val in zip(multi_indices, doc_max):
            output[idx] = val
    return output


class SQLiteSemanticCandidateIndex:
    """Persist document embeddings and provide both shortlist and score hooks."""

    def __init__(
        self,
        cache_path: str | Path,
        *,
        embedder: TextEmbedder,
        model_id: str,
        allow_rebuild: bool,
        batch_size: int = 32,
        source_layers: Sequence[str] | None = None,
    ):
        if not model_id.strip():
            raise ValueError("semantic model_id must not be empty")
        if batch_size <= 0:
            raise ValueError("semantic batch_size must be positive")
        self.cache_path = str(cache_path)
        self.embedder = embedder
        self.model_id = model_id.strip()
        self.allow_rebuild = bool(allow_rebuild)
        self.batch_size = int(batch_size)
        self.source_layers = (
            frozenset(str(layer) for layer in source_layers if str(layer))
            if source_layers is not None
            else None
        )
        if self.source_layers is not None and not self.source_layers:
            raise ValueError("semantic source_layers must not be empty")
        if not self.allow_rebuild:
            if self.cache_path == ":memory:" or not Path(self.cache_path).is_file():
                raise FileNotFoundError("read-only semantic cache does not exist")
            connection_target = Path(self.cache_path).resolve().as_uri() + "?mode=ro"
            self._connection = sqlite3.connect(
                connection_target,
                timeout=30,
                check_same_thread=False,
                uri=True,
            )
        else:
            if self.cache_path != ":memory:":
                Path(self.cache_path).parent.mkdir(parents=True, exist_ok=True)
            self._connection = sqlite3.connect(
                self.cache_path,
                timeout=30,
                check_same_thread=False,
            )
        self._connection.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._revision = ""
        self._ready = False
        self._text_cache_loaded = False
        self._vectors: dict[str, Any] = {}
        self._vectors_by_digest: dict[str, Any] = {}
        self._query_vectors: dict[str, Any] = {}
        self._prepared_select_cache: dict[tuple[str, ...], Any] = {}
        try:
            if self.allow_rebuild:
                self._ensure_schema()
            else:
                self._validate_schema()
        except Exception:
            self._connection.close()
            raise

    def close(self) -> None:
        with self._lock:
            self._prepared_select_cache.clear()
            self._connection.close()

    def _ensure_schema(self) -> None:
        with self._connection:
            self._connection.execute(
                "CREATE TABLE IF NOT EXISTS semantic_index_meta ("
                "key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            schema_row = self._connection.execute(
                "SELECT value FROM semantic_index_meta WHERE key='schema_version'"
            ).fetchone()
            if schema_row is not None and str(schema_row["value"]) != _SCHEMA_VERSION:
                self._connection.execute("DROP TABLE IF EXISTS semantic_documents")
                self._connection.execute("DROP TABLE IF EXISTS semantic_text_cache")
                self._connection.execute("DELETE FROM semantic_index_meta")
            self._connection.execute(
                "CREATE TABLE IF NOT EXISTS semantic_documents ("
                "document_key TEXT PRIMARY KEY, source_layer TEXT NOT NULL, "
                "text_digest TEXT NOT NULL, dimension INTEGER NOT NULL, passage_count INTEGER NOT NULL, "
                "vector BLOB NOT NULL)"
            )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_semantic_documents_layer "
                "ON semantic_documents(source_layer)"
            )
            self._connection.execute(
                "CREATE TABLE IF NOT EXISTS semantic_text_cache ("
                "model_id TEXT NOT NULL, text_digest TEXT NOT NULL, "
                "dimension INTEGER NOT NULL, passage_count INTEGER NOT NULL, "
                "vector BLOB NOT NULL, PRIMARY KEY (model_id, text_digest))"
            )
            self._connection.execute(
                "INSERT INTO semantic_index_meta(key, value) VALUES('schema_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (_SCHEMA_VERSION,),
            )

    def _validate_schema(self) -> None:
        try:
            schema_row = self._connection.execute(
                "SELECT value FROM semantic_index_meta WHERE key='schema_version'"
            ).fetchone()
            columns = {
                str(row["name"])
                for row in self._connection.execute(
                    "PRAGMA table_info(semantic_documents)"
                ).fetchall()
            }
        except sqlite3.Error as exc:
            raise SemanticIndexNotReadyError(
                "semantic cache schema is unavailable"
            ) from exc
        expected = {
            "document_key",
            "source_layer",
            "text_digest",
            "dimension",
            "passage_count",
            "vector",
        }
        if (
            schema_row is None
            or str(schema_row["value"]) != _SCHEMA_VERSION
            or not expected.issubset(columns)
        ):
            raise SemanticIndexNotReadyError(
                "semantic cache schema does not match the reader"
            )

    def _effective_text_digest(self, text: str) -> str:
        salt_fn = getattr(self.embedder, "passage_digest_salt", None)
        salt = salt_fn(text) if callable(salt_fn) else ""
        return _text_digest(f"{salt}{text}") if salt else _text_digest(text)

    def _documents_revision(self, documents: Sequence[RecallDocument]) -> str:
        digest = hashlib.sha256()
        digest.update(self.model_id.encode("utf-8"))
        digest.update(b"\0")
        for document in sorted(documents, key=_document_key):
            digest.update(_document_key(document).encode("utf-8"))
            digest.update(b"\0")
            digest.update(self._effective_text_digest(document.semantic_text).encode("ascii"))
            digest.update(b"\0")
        return digest.hexdigest()

    def _indexed_documents(
        self,
        documents: Sequence[RecallDocument],
    ) -> tuple[RecallDocument, ...]:
        if self.source_layers is None:
            return tuple(documents)
        return tuple(
            document
            for document in documents
            if document.source_layer in self.source_layers
        )

    @staticmethod
    def _decode_vector(row: sqlite3.Row):
        import numpy as np

        vector = np.frombuffer(row["vector"], dtype="<f4").copy()
        if vector.size != int(row["dimension"]) * int(row["passage_count"]):
            raise ValueError("persisted embedding dimension does not match payload")
        return _normalised_passages(vector.reshape(int(row["passage_count"]), int(row["dimension"])))

    def _load_persisted_vectors(self) -> None:
        rows = self._connection.execute(
            "SELECT document_key, text_digest, dimension, passage_count, vector "
            "FROM semantic_documents"
        ).fetchall()
        vectors: dict[str, Any] = {}
        by_digest: dict[str, Any] = {}
        for row in rows:
            vector = self._decode_vector(row)
            vectors[str(row["document_key"])] = vector
            by_digest.setdefault(str(row["text_digest"]), vector)
        self._vectors = vectors
        self._vectors_by_digest = by_digest
        self._prepared_select_cache.clear()
        self._load_text_cache_rows()

    def _load_text_cache_rows(self) -> None:
        try:
            rows = self._connection.execute(
                "SELECT text_digest, dimension, passage_count, vector "
                "FROM semantic_text_cache WHERE model_id=?",
                (self.model_id,),
            ).fetchall()
        except sqlite3.OperationalError:
            self._text_cache_loaded = True
            return
        for row in rows:
            self._vectors_by_digest.setdefault(
                str(row["text_digest"]),
                self._decode_vector(row),
            )
        self._text_cache_loaded = True

    def synchronize(self, documents: Sequence[RecallDocument]) -> bool:
        """Synchronize vectors, embedding only changed or previously unseen text."""

        indexed_documents = self._indexed_documents(documents)
        revision = self._documents_revision(indexed_documents)
        with self._lock:
            if revision == self._revision and len(self._vectors) == len(indexed_documents):
                self._ready = True
                return False
            meta = {
                str(row["key"]): str(row["value"])
                for row in self._connection.execute(
                    "SELECT key, value FROM semantic_index_meta"
                ).fetchall()
            }
            if (
                meta.get("documents_revision") == revision
                and meta.get("model_id") == self.model_id
            ):
                self._load_persisted_vectors()
                self._revision = revision
                self._ready = True
                return False

            if not self.allow_rebuild:
                raise SemanticIndexNotReadyError(
                    "semantic cache is missing or stale; rebuild it offline"
                )

            reusable: dict[tuple[str, str], Any] = {}
            if meta.get("model_id") == self.model_id:
                for row in self._connection.execute(
                    "SELECT document_key, text_digest, dimension, passage_count, vector "
                    "FROM semantic_documents"
                ).fetchall():
                    reusable[(str(row["document_key"]), str(row["text_digest"]))] = (
                        self._decode_vector(row)
                    )

            pending: list[tuple[str, str, str]] = []
            vectors: dict[str, Any] = {}
            for document in indexed_documents:
                key = _document_key(document)
                digest = self._effective_text_digest(document.semantic_text)
                cached = reusable.get((key, digest))
                if cached is None:
                    pending.append((key, digest, document.semantic_text))
                else:
                    vectors[key] = cached

            if pending:
                encoded = self._embed_passages(
                    [text for _, _, text in pending],
                    batch_size=self.batch_size,
                )
                if len(encoded) != len(pending):
                    raise ValueError("embedder returned the wrong document vector count")
                for (key, _digest, _text), value in zip(pending, encoded):
                    vectors[key] = _normalised_passages(value)

            rows = []
            by_digest: dict[str, Any] = {}
            for document in indexed_documents:
                key = _document_key(document)
                digest = self._effective_text_digest(document.semantic_text)
                vector = vectors[key]
                by_digest.setdefault(digest, vector)
                rows.append(
                    (
                        key,
                        document.source_layer,
                        digest,
                        int(vector.shape[1]),
                        int(vector.shape[0]),
                        vector.astype("<f4", copy=False).tobytes(),
                    )
                )
            with self._connection:
                if meta.get("model_id") and meta.get("model_id") != self.model_id:
                    self._connection.execute(
                        "DELETE FROM semantic_text_cache WHERE model_id != ?",
                        (self.model_id,),
                    )
                self._connection.execute("DELETE FROM semantic_documents")
                self._connection.executemany(
                    "INSERT INTO semantic_documents("
                    "document_key, source_layer, text_digest, dimension, passage_count, vector"
                    ") VALUES (?, ?, ?, ?, ?, ?)",
                    rows,
                )
                self._connection.executemany(
                    "INSERT INTO semantic_index_meta(key, value) VALUES(?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (
                        ("model_id", self.model_id),
                        ("documents_revision", revision),
                    ),
                )
            self._vectors = vectors
            self._vectors_by_digest = by_digest
            self._prepared_select_cache.clear()
            self._load_text_cache_rows()
            self._query_vectors.clear()
            self._revision = revision
            self._ready = True
            return True

    def invalidate(self) -> None:
        with self._lock:
            self._revision = ""
            self._ready = False
            self._text_cache_loaded = False
            self._vectors.clear()
            self._vectors_by_digest.clear()
            self._query_vectors.clear()
            self._prepared_select_cache.clear()

    def _embed_passages(self, texts, batch_size=32):
        embed = getattr(self.embedder, 'embed_passages', None)
        return (embed(texts, batch_size=batch_size) if callable(embed)
                else self.embedder.embed_texts(texts, batch_size=batch_size))

    def _query_vector(self, text: str):
        digest = _text_digest(f"{self.model_id}\0{text}")
        vector = self._query_vectors.get(digest)
        if vector is None:
            embed_query = getattr(self.embedder, "embed_query", None)
            embed_query_passages = getattr(self.embedder, "embed_query_passages", None)
            vector = _normalised_passages(
                embed_query_passages(text) if callable(embed_query_passages) else embed_query(text)
                if callable(embed_query_passages) or callable(embed_query)
                else self.embedder.embed_text(text)
            )
            if len(self._query_vectors) >= 2048:
                self._query_vectors.clear()
            self._query_vectors[digest] = vector
        return vector

    def select(
        self,
        documents: Sequence[RecallDocument],
        query: RecallQuery,
        *,
        limit: int,
    ) -> tuple[RecallDocument, ...]:
        if limit <= 0:
            raise ValueError("semantic candidate limit must be positive")
        if not self._ready:
            raise SemanticIndexNotReadyError(
                "semantic cache has not passed revision validation"
            )
        eligible = [
            document
            for document in self._indexed_documents(documents)
            if EventRecallIndex._matches_filters(document, query)
        ]
        if len(eligible) <= limit:
            return tuple(eligible)
        with self._lock:
            query_vector = self._query_vector(query.text)
            doc_keys = tuple(_document_key(document) for document in eligible)
            prepared = self._prepared_select_cache.get(doc_keys)
            if prepared is None:
                vectors = []
                for key in doc_keys:
                    vector = self._vectors.get(key)
                    if vector is None:
                        raise RuntimeError("semantic index is not synchronized")
                    vectors.append(vector)
                prepared = _prepare_vectors_for_scoring(vectors)
                if len(eligible) >= 64:
                    if len(self._prepared_select_cache) >= 8:
                        self._prepared_select_cache.clear()
                    self._prepared_select_cache[doc_keys] = prepared
            scores = _score_prepared(prepared, query_vector)
        scored = list(zip(scores, eligible))
        scored.sort(
            key=lambda item: (
                -item[0],
                item[1].active_date_from,
                item[1].document_id,
            )
        )
        from .recurrence import diversify_ranked_documents
        return diversify_ranked_documents([document for _, document in scored], limit)

    def _ensure_vectors_by_digest(
        self,
        texts: Sequence[str],
        *,
        persist: bool = False,
    ) -> tuple[list[Any], int]:
        if not self._text_cache_loaded:
            self._load_text_cache_rows()
        missing: list[tuple[str, str]] = []
        seen_missing: set[str] = set()
        for text in texts:
            digest = self._effective_text_digest(text)
            if digest not in self._vectors_by_digest and digest not in seen_missing:
                seen_missing.add(digest)
                missing.append((digest, text))
        if missing:
            encoded = self._embed_passages(
                [text for _, text in missing],
                batch_size=self.batch_size,
            )
            if len(encoded) != len(missing):
                raise ValueError("embedder returned the wrong scoring vector count")
            persisted_rows: list[tuple[str, str, int, int, bytes]] = []
            for (digest, _text), value in zip(missing, encoded):
                vec = _normalised_passages(value)
                self._vectors_by_digest[digest] = vec
                if persist and self.allow_rebuild:
                    persisted_rows.append(
                        (
                            self.model_id,
                            digest,
                            int(vec.shape[1]),
                            int(vec.shape[0]),
                            vec.astype("<f4", copy=False).tobytes(),
                        )
                    )
            if persisted_rows:
                with self._connection:
                    self._connection.executemany(
                        "INSERT OR IGNORE INTO semantic_text_cache("
                        "model_id, text_digest, dimension, passage_count, vector"
                        ") VALUES (?, ?, ?, ?, ?)",
                        persisted_rows,
                    )
        vectors = [self._vectors_by_digest[self._effective_text_digest(text)] for text in texts]
        return vectors, len(missing)

    def prewarm_texts(self, texts: Sequence[str], *, persist: bool = True) -> int:
        """Ensure embeddings for persistent text items exist in memory and SQLite cache."""
        if not texts:
            return 0
        with self._lock:
            _vectors, embedded_count = self._ensure_vectors_by_digest(
                texts,
                persist=persist,
            )
            return embedded_count

    def _score_ready(
        self,
        query: str,
        texts: Sequence[str],
        *,
        persist: bool,
    ) -> list[float]:
        with self._lock:
            if not self._ready:
                raise SemanticIndexNotReadyError(
                    "semantic cache has not passed revision validation"
                )
            if not texts:
                return []
            query_vector = self._query_vector(query)
            vectors, _ = self._ensure_vectors_by_digest(texts, persist=persist)
            return _score_prepared(_prepare_vectors_for_scoring(vectors), query_vector)

    def score(self, query: str, texts: Sequence[str]) -> Sequence[float]:
        """Score shortlisted text using the same normalized vector cache."""
        return self._score_ready(query, texts, persist=False)

    def score_documents(self, query: str, texts: Sequence[str]) -> list[float]:
        """Score persistent recall document texts, persisting missing vectors when rebuild is allowed."""
        return self._score_ready(query, texts, persist=True)

    def prune_unreachable_text_cache(
        self,
        reachable_texts: Sequence[str],
        *,
        vacuum_incremental: bool = True,
    ) -> dict[str, int]:
        """Remove derived semantic_text_cache vectors that are unreachable or duplicate semantic_documents."""
        if not self.allow_rebuild:
            raise PermissionError("read-only semantic cache cannot prune vectors")
        with self._lock:
            reachable_digests = {
                self._effective_text_digest(text)
                for text in reachable_texts
                if text
            }
            before_count = int(
                self._connection.execute("SELECT COUNT(*) FROM semantic_text_cache").fetchone()[0]
            )
            doc_digests = {
                str(row[0])
                for row in self._connection.execute("SELECT text_digest FROM semantic_documents").fetchall()
            }
            self._connection.execute(
                "CREATE TEMP TABLE IF NOT EXISTS _reachable_semantic_digests "
                "(text_digest TEXT PRIMARY KEY)"
            )
            with self._connection:
                self._connection.execute("DELETE FROM _reachable_semantic_digests")
                if reachable_digests:
                    self._connection.executemany(
                        "INSERT OR IGNORE INTO _reachable_semantic_digests(text_digest) VALUES (?)",
                        ((digest,) for digest in reachable_digests),
                    )
                removed_rows = self._connection.execute(
                    "SELECT model_id, text_digest FROM semantic_text_cache "
                    "WHERE model_id != ? "
                    "   OR text_digest IN (SELECT text_digest FROM semantic_documents) "
                    "   OR text_digest NOT IN (SELECT text_digest FROM _reachable_semantic_digests)",
                    (self.model_id,),
                ).fetchall()
                deleted = 0
                if removed_rows:
                    cursor = self._connection.execute(
                        "DELETE FROM semantic_text_cache "
                        "WHERE model_id != ? "
                        "   OR text_digest IN (SELECT text_digest FROM semantic_documents) "
                        "   OR text_digest NOT IN (SELECT text_digest FROM _reachable_semantic_digests)",
                        (self.model_id,),
                    )
                    deleted = max(0, int(cursor.rowcount or 0))
                self._connection.execute("DELETE FROM _reachable_semantic_digests")
            for row in removed_rows:
                if str(row["model_id"]) == self.model_id:
                    digest = str(row["text_digest"])
                    if digest not in doc_digests:
                        self._vectors_by_digest.pop(digest, None)
            if deleted > 0 and vacuum_incremental:
                mode_row = self._connection.execute("PRAGMA auto_vacuum").fetchone()
                if mode_row and int(mode_row[0]) == 2:
                    self._connection.execute("PRAGMA incremental_vacuum")
            after_count = int(
                self._connection.execute("SELECT COUNT(*) FROM semantic_text_cache").fetchone()[0]
            )
            return {
                "before_count": before_count,
                "deleted_count": deleted,
                "after_count": after_count,
            }

    def score_cached(
        self,
        query: str,
        texts: Sequence[str],
        *,
        persist: bool = True,
    ) -> list[float]:
        """Score persistent text items using cached/persisted digest vectors."""
        if not texts:
            return []
        with self._lock:
            query_vector = self._query_vector(query)
            vectors, _ = self._ensure_vectors_by_digest(texts, persist=persist)
            return _score_prepared(_prepare_vectors_for_scoring(vectors), query_vector)

    def score_many(
        self,
        queries: Sequence[str],
        texts: Sequence[str],
        *,
        persist: bool = True,
    ) -> list[list[float]]:
        """Score multiple queries against persistent texts with a single vector pack."""
        if not queries:
            return []
        if not texts:
            return [[] for _ in queries]
        with self._lock:
            vectors, _ = self._ensure_vectors_by_digest(texts, persist=persist)
            prepared = _prepare_vectors_for_scoring(vectors)
            return [_score_prepared(prepared, self._query_vector(q)) for q in queries]

    def score_dialogue(self, query: str, texts: Sequence[str]) -> Sequence[float]:
        """Compare the live exchange without retaining turn-specific passage vectors."""
        with self._lock:
            vector = self._query_vector(query)
            return [_similarity(_normalised_passages(item), vector) for item in
                    self._embed_passages(texts, batch_size=self.batch_size)]

    def __call__(self, query: str, texts: Sequence[str]) -> Sequence[float]:
        return self.score(query, texts)


class HybridRecallCandidateSelector:
    """Reserve bounded shortlist capacity for FTS and semantic candidates."""

    def __init__(
        self,
        lexical: RecallCandidateSelector,
        semantic: RecallCandidateSelector,
        *,
        semantic_share: float = 1 / 3,
    ):
        if not 0 < semantic_share < 1:
            raise ValueError("semantic_share must be within (0, 1)")
        self.lexical = lexical
        self.semantic = semantic
        self.semantic_share = float(semantic_share)
        self.semantic_status = "not_synchronized"

    def synchronize(self, documents: Sequence[RecallDocument]) -> bool:
        lexical_changed = self.lexical.synchronize(documents)
        try:
            semantic_changed = self.semantic.synchronize(documents)
            self.semantic_status = "ok"
        except Exception as exc:
            semantic_changed = False
            self.semantic_status = f"error:{type(exc).__name__}"
        return lexical_changed or semantic_changed

    def invalidate(self) -> None:
        self.lexical.invalidate()
        self.semantic.invalidate()
        self.semantic_status = "not_synchronized"

    def select(
        self,
        documents: Sequence[RecallDocument],
        query: RecallQuery,
        *,
        limit: int,
    ) -> tuple[RecallDocument, ...]:
        if limit <= 0:
            raise ValueError("hybrid candidate limit must be positive")
        lexical_items = self.lexical.select(documents, query, limit=limit)
        if self.semantic_status != "ok":
            return lexical_items
        semantic_budget = min(limit, max(1, round(limit * self.semantic_share)))
        try:
            semantic_items = self.semantic.select(
                documents,
                query,
                limit=semantic_budget,
            )
            if query.context_text and semantic_budget >= 3:
                context_budget = max(1, semantic_budget // 3)
                context_items = self.semantic.select(
                    documents, replace(query, text=query.context_text, context_text=''),
                    limit=context_budget)
                semantic_items = (*semantic_items[:semantic_budget-context_budget],
                                  *context_items, *semantic_items[semantic_budget-context_budget:])
        except Exception as exc:
            self.semantic_status = f"error:{type(exc).__name__}"
            return lexical_items

        lexical_primary = max(0, limit - semantic_budget)
        selected: list[RecallDocument] = []
        seen: set[str] = set()

        def add(items: Sequence[RecallDocument]) -> None:
            for document in items:
                if len(selected) >= limit:
                    return
                key = _document_key(document)
                if key in seen:
                    continue
                seen.add(key)
                selected.append(document)

        from .recurrence import diversify_ranked_documents
        # The hybrid's lexical-share slice is itself another shortlist boundary.
        if lexical_primary:
            add(diversify_ranked_documents(lexical_items, lexical_primary))
        add(semantic_items)
        add(lexical_items[lexical_primary:])
        return tuple(selected)


def enable_incremental_auto_vacuum(
    cache_path: str | Path,
    *,
    vacuum_even_if_enabled: bool = True,
) -> dict[str, Any]:
    """Offline helper: enable INCREMENTAL auto_vacuum on a semantic vector cache DB."""
    path = Path(cache_path)
    if not path.is_file():
        raise FileNotFoundError(f"semantic cache DB not found: {path}")

    def total_bytes() -> int:
        return sum(
            candidate.stat().st_size
            for suffix in ("", "-wal", "-shm")
            if (candidate := Path(f"{path}{suffix}")).is_file()
        )

    before_bytes = total_bytes()
    conn = sqlite3.connect(path, timeout=30)
    try:
        conn.isolation_level = None
        before_mode = int(conn.execute("PRAGMA auto_vacuum").fetchone()[0])
        freelist = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
        if before_mode != 2:
            conn.execute("PRAGMA auto_vacuum = INCREMENTAL")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        vacuumed = False
        if before_mode != 2 or freelist > 0 or vacuum_even_if_enabled:
            conn.execute("VACUUM")
            vacuumed = True
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        after_mode = int(conn.execute("PRAGMA auto_vacuum").fetchone()[0])
        chk = conn.execute("PRAGMA integrity_check").fetchone()
        integrity_ok = bool(chk and str(chk[0]).casefold() == "ok")
    finally:
        conn.close()

    return {
        "cache_path": str(path),
        "before_auto_vacuum": before_mode,
        "after_auto_vacuum": after_mode,
        "vacuumed": vacuumed,
        "integrity_ok": integrity_ok,
        "before_file_bytes": before_bytes,
        "after_file_bytes": total_bytes(),
    }


__all__ = [
    "HybridRecallCandidateSelector",
    "QueryInstructionEmbedder",
    "SemanticIndexNotReadyError",
    "SQLiteSemanticCandidateIndex",
    "TextEmbedder",
    "enable_incremental_auto_vacuum",
]
