"""Rebuildable lexical candidate shortlist for Memory V2 recall.

The sidecar is deliberately not a memory authority.  It stores stable document
keys and derived search tokens only; callers always hydrate and rank the
current read-model documents from their authoritative sources.
"""

from __future__ import annotations

import hashlib
import heapq
import re
import sqlite3
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Sequence

from .recall import EventRecallIndex, RecallDocument, RecallQuery
from .recall_occurrence import occurrence_terms
from .recurrence import diversify_ranked_documents


_INDEX_SCHEMA_VERSION = "memory-v2-recall-fts-v1"
_LATIN_RE = re.compile(r"[a-z0-9][a-z0-9_.-]+", re.IGNORECASE)
_HAN_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


def _fts_tokens(value: str) -> tuple[str, ...]:
    """Tokenize Chinese as character bigrams and preserve Latin terms.

    SQLite's built-in unicode tokenizer does not segment unspaced Chinese.
    Materialising bigrams gives FTS a deterministic, local candidate signal;
    the existing ranker remains responsible for relevance.
    """

    tokens: list[str] = []
    seen: set[str] = set()

    def add(token: str) -> None:
        clean = token.casefold().strip()
        if clean and clean not in seen:
            seen.add(clean)
            tokens.append(clean)

    for token in occurrence_terms(value):
        add(token)
    for token in _LATIN_RE.findall(value):
        add(token)
    for run in _HAN_RUN_RE.findall(value):
        if len(run) == 1:
            add(run)
            continue
        for index in range(len(run) - 1):
            add(run[index : index + 2])
    return tuple(tokens)


def _document_key(document: RecallDocument) -> str:
    return f"{document.source_layer}\x1f{document.document_id}"


def _document_digest(document: RecallDocument) -> str:
    digest = hashlib.sha256()
    for part in (
        document.source_layer,
        document.active_date_from,
        document.active_date_to,
        document.date_from,
        document.date_to,
        document.search_text,
    ):
        digest.update(str(part).encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def _fts_row(document: RecallDocument) -> tuple[str, str, str, str, str, str, str]:
    return (
        _document_key(document),
        document.source_layer,
        document.active_date_from,
        document.active_date_to,
        document.date_from,
        document.date_to,
        " ".join(_fts_tokens(document.search_text)),
    )


class SQLiteFTSCandidateSelector:
    """Select a bounded lexical shortlist without becoming a fact source."""

    def __init__(self, cache_path: str | Path):
        self.cache_path = str(cache_path)
        if self.cache_path != ":memory:":
            Path(self.cache_path).parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(
            self.cache_path,
            timeout=30,
            check_same_thread=False,
        )
        self._connection.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._revision = ""
        self._query_cache: OrderedDict[
            tuple[str, str, str, str], dict[str, tuple[str, ...]]
        ] = OrderedDict()
        self._ensure_schema()

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def _ensure_schema(self) -> None:
        with self._connection:
            self._connection.execute(
                "CREATE TABLE IF NOT EXISTS recall_index_meta ("
                "key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            schema_row = self._connection.execute(
                "SELECT value FROM recall_index_meta WHERE key='schema_version'"
            ).fetchone()
            if schema_row is not None and str(schema_row["value"]) != _INDEX_SCHEMA_VERSION:
                self._connection.execute("DROP TABLE IF EXISTS recall_documents_fts")
                self._connection.execute("DROP TABLE IF EXISTS recall_document_digests")
                self._connection.execute("DELETE FROM recall_index_meta")
            self._connection.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS recall_documents_fts USING fts5("
                "document_key UNINDEXED, source_layer UNINDEXED, "
                "active_date_from UNINDEXED, active_date_to UNINDEXED, "
                "date_from UNINDEXED, date_to UNINDEXED, tokens, "
                "tokenize='unicode61 remove_diacritics 2')"
            )
            self._connection.execute(
                "CREATE TABLE IF NOT EXISTS recall_document_digests ("
                "document_key TEXT PRIMARY KEY, digest TEXT NOT NULL, fts_rowid INTEGER NOT NULL)"
            )
            self._connection.execute(
                "INSERT INTO recall_index_meta(key, value) VALUES('schema_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (_INDEX_SCHEMA_VERSION,),
            )

    @staticmethod
    def _documents_revision(documents: Sequence[RecallDocument]) -> str:
        # Refresh old token rows through the normal atomic synchronize path.
        digest = hashlib.sha256(b'fts-terms-v2\0')
        for document in sorted(documents, key=_document_key):
            digest.update(_document_key(document).encode("utf-8"))
            digest.update(b"\0")
            digest.update(document.search_text.encode("utf-8"))
            digest.update(b"\0")
        return digest.hexdigest()

    def _rebuild_all(self, current_by_key: dict[str, tuple[RecallDocument, str]]) -> None:
        rows = [_fts_row(document) for document, _ in current_by_key.values()]
        self._connection.execute("DELETE FROM recall_documents_fts")
        self._connection.execute("DELETE FROM recall_document_digests")
        self._connection.executemany(
            "INSERT INTO recall_documents_fts("
            "document_key, source_layer, active_date_from, active_date_to, "
            "date_from, date_to, tokens) VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        rowid_by_key = {
            str(row["document_key"]): int(row["rowid"])
            for row in self._connection.execute(
                "SELECT rowid, document_key FROM recall_documents_fts"
            ).fetchall()
        }
        self._connection.executemany(
            "INSERT INTO recall_document_digests(document_key, digest, fts_rowid) VALUES (?, ?, ?)",
            [
                (key, digest, rowid_by_key[key])
                for key, (_, digest) in current_by_key.items()
            ],
        )

    def synchronize(self, documents: Sequence[RecallDocument]) -> bool:
        """Make the sidecar reflect the current materialized read model.

        Returns True when rows were rebuilt or incrementally updated.  A
        matching persisted revision is reused across process restarts.
        """

        revision = self._documents_revision(documents)
        with self._lock:
            if revision == self._revision:
                return False
            stored = self._connection.execute(
                "SELECT value FROM recall_index_meta WHERE key='documents_revision'"
            ).fetchone()
            if stored is not None and str(stored["value"]) == revision:
                self._revision = revision
                return False
            existing_rows = self._connection.execute(
                "SELECT document_key, digest, fts_rowid FROM recall_document_digests"
            ).fetchall()
            existing = {
                str(row["document_key"]): (str(row["digest"]), int(row["fts_rowid"]))
                for row in existing_rows
            }
            fts_count = int(
                self._connection.execute("SELECT COUNT(*) FROM recall_documents_fts").fetchone()[0]
            )
            current_by_key = {
                _document_key(document): (document, _document_digest(document))
                for document in documents
            }
            removed_keys = existing.keys() - current_by_key.keys()
            changed_keys = [
                key
                for key, (_, digest) in current_by_key.items()
                if key not in existing or existing[key][0] != digest
            ]
            total_diff = len(removed_keys) + len(changed_keys)
            use_incremental = (
                bool(existing)
                and len(existing) == fts_count
                and total_diff > 0
                and total_diff < max(1, len(current_by_key) // 2)
            )
            with self._connection:
                if use_incremental:
                    delete_keys = set(removed_keys) | (set(changed_keys) & existing.keys())
                    for key in delete_keys:
                        self._connection.execute(
                            "DELETE FROM recall_documents_fts WHERE rowid=?",
                            (existing[key][1],),
                        )
                        self._connection.execute(
                            "DELETE FROM recall_document_digests WHERE document_key=?",
                            (key,),
                        )
                    for key in changed_keys:
                        document, digest = current_by_key[key]
                        cursor = self._connection.execute(
                            "INSERT INTO recall_documents_fts("
                            "document_key, source_layer, active_date_from, active_date_to, "
                            "date_from, date_to, tokens) VALUES (?, ?, ?, ?, ?, ?, ?)",
                            _fts_row(document),
                        )
                        self._connection.execute(
                            "INSERT OR REPLACE INTO recall_document_digests("
                            "document_key, digest, fts_rowid) VALUES (?, ?, ?)",
                            (key, digest, int(cursor.lastrowid)),
                        )
                else:
                    self._rebuild_all(current_by_key)
                self._connection.execute(
                    "INSERT INTO recall_index_meta(key, value) "
                    "VALUES('documents_revision', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (revision,),
                )
            if self.cache_path != ":memory:":
                page_count = int(self._connection.execute("PRAGMA page_count").fetchone()[0])
                freelist_count = int(self._connection.execute("PRAGMA freelist_count").fetchone()[0])
                if freelist_count > max(1024, page_count // 4):
                    self._connection.execute("VACUUM")
            self._revision = revision
            self._query_cache.clear()
            return True

    def invalidate(self) -> None:
        """Forget the in-process revision; persisted rows remain rebuildable."""

        with self._lock:
            self._revision = ""
            self._query_cache.clear()

    def _layer_ranked_keys(
        self,
        match_expression: str,
        date_prefix: str,
        date_from: str,
        date_to: str,
        layer: str,
    ) -> tuple[str, ...]:
        cache_key = (match_expression, date_prefix, date_from, date_to)
        with self._lock:
            cached = self._query_cache.get(cache_key)
            if cached is not None:
                self._query_cache.move_to_end(cache_key)
                return cached.get(layer, ())
            conditions = ["recall_documents_fts MATCH ?"]
            parameters: list[object] = [match_expression]
            if date_from:
                conditions.append(f"({date_prefix}_to='' OR {date_prefix}_to>=?)")
                parameters.append(date_from)
            if date_to:
                conditions.append(f"({date_prefix}_from='' OR {date_prefix}_from<=?)")
                parameters.append(date_to)
            rows = self._connection.execute(
                "SELECT document_key, source_layer FROM recall_documents_fts WHERE "
                + " AND ".join(conditions)
                + " ORDER BY rank, rowid",
                tuple(parameters),
            ).fetchall()
            buckets: dict[str, list[str]] = {}
            for row in rows:
                buckets.setdefault(str(row["source_layer"]), []).append(
                    str(row["document_key"])
                )
            frozen = {name: tuple(keys) for name, keys in buckets.items()}
            self._query_cache[cache_key] = frozen
            if len(self._query_cache) > 8:
                self._query_cache.popitem(last=False)
            return frozen.get(layer, ())

    def search_document_keys(
        self,
        match_expression: str,
        *,
        date_from: str = "",
        date_to: str = "",
        layers: Sequence[str] = (),
        limit: int = 300,
    ) -> tuple[str, ...]:
        """Return FTS-ranked document keys directly for exact source verification."""
        if not match_expression or limit <= 0:
            return ()
        with self._lock:
            conditions = ["recall_documents_fts MATCH ?"]
            parameters: list[object] = [match_expression]
            if date_from:
                conditions.append("(active_date_to='' OR active_date_to>=?)")
                parameters.append(date_from)
            if date_to:
                conditions.append("(active_date_from='' OR active_date_from<=?)")
                parameters.append(date_to)
            if layers:
                placeholders = ",".join("?" for _ in layers)
                conditions.append(f"source_layer IN ({placeholders})")
                parameters.extend(layers)
            rows = self._connection.execute(
                "SELECT document_key FROM recall_documents_fts WHERE "
                + " AND ".join(conditions)
                + " ORDER BY rank, rowid LIMIT ?",
                (*parameters, int(limit)),
            ).fetchall()
            return tuple(str(row["document_key"]) for row in rows)

    @staticmethod
    def _fallback_order(
        documents: Sequence[RecallDocument], query: RecallQuery
    ) -> list[RecallDocument]:
        if query.sort_mode == "earliest":
            return sorted(
                documents,
                key=lambda item: (
                    item.active_date_from
                    if query.date_basis == "active_date"
                    else item.date_from
                )
                or "9999-99-99",
            )
        return sorted(
            documents,
            key=lambda item: (
                (
                    item.active_date_to
                    if query.date_basis == "active_date"
                    else item.date_to
                )
                or "",
                item.importance,
                item.confidence,
                item.document_id,
            ),
            reverse=True,
        )

    def select(
        self,
        documents: Sequence[RecallDocument],
        query: RecallQuery,
        *,
        limit: int,
    ) -> tuple[RecallDocument, ...]:
        if limit <= 0:
            raise ValueError("candidate shortlist limit must be positive")
        eligible = [
            document
            for document in documents
            if EventRecallIndex._matches_filters(document, query)
        ]
        if len(eligible) <= limit:
            return tuple(eligible)

        query_tokens = _fts_tokens(
            "\n".join((query.text, *query.variants, *query.entity_terms))
        )
        selected: list[RecallDocument] = []
        selected_keys: set[str] = set()
        by_key = {_document_key(document): document for document in eligible}
        if query_tokens:
            match_expression = " OR ".join(f'"{token}"' for token in query_tokens)
            layer = documents[0].source_layer if documents else ""
            date_prefix = "active_date" if query.date_basis == "active_date" else "date"
            # Gather a bounded ranked window BEFORE applying family quotas while
            # sharing one FTS scan across layers for identical query terms.
            scan_limit = max(limit, min(max(limit * 3, 256), max(limit, 960)))
            ranked_keys = self._layer_ranked_keys(
                match_expression,
                date_prefix,
                query.date_from or "",
                query.date_to or "",
                layer,
            )
            for key in ranked_keys:
                document = by_key.get(key)
                if document is None or key in selected_keys:
                    continue
                selected.append(document)
                selected_keys.add(key)
                if len(selected) >= scan_limit:
                    break

        selected = list(diversify_ranked_documents(selected, limit))
        selected_keys = {_document_key(document) for document in selected}

        # A bounded deterministic tail preserves date-only/structured queries
        # and gives the final ranker a weak fallback when wording has no overlap.
        fallback_limit = min(12, limit)
        room = min(fallback_limit, max(0, limit - len(selected)))
        if room > 0:
            if query.sort_mode != "earliest" and len(eligible) > 64:
                date_field = "active_date_to" if query.date_basis == "active_date" else "date_to"
                tail = heapq.nlargest(
                    room,
                    (doc for doc in eligible if _document_key(doc) not in selected_keys),
                    key=lambda item: (
                        getattr(item, date_field) or "",
                        item.importance,
                        item.confidence,
                        item.document_id,
                    ),
                )
                for document in tail:
                    selected.append(document)
                    selected_keys.add(_document_key(document))
            else:
                for document in self._fallback_order(eligible, query):
                    if len(selected) >= limit or fallback_limit <= 0:
                        break
                    key = _document_key(document)
                    if key in selected_keys:
                        continue
                    selected.append(document)
                    selected_keys.add(key)
                    fallback_limit -= 1
        return tuple(selected)


__all__ = ["SQLiteFTSCandidateSelector"]
