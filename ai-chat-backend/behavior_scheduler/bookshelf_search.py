"""Hybrid, read-only search over AI's bookshelf archives.

The archive SQLite database remains authoritative.  This module builds a
rebuildable sidecar vector cache whose rows retain stable source identifiers;
cache loss or embedding failure therefore degrades to lexical/fuzzy search
without changing archive data.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import hashlib
from functools import cached_property
import logging
import os
from pathlib import Path
import re
import sqlite3
import threading
from time import perf_counter
from typing import Any, Iterable, Optional



logger = logging.getLogger(__name__)

_SPACE_RE = re.compile(r"\s+")
_LATIN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,}")
_SECRET_RE = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|token|secret|password|authorization)"
    r"\s*[:=]\s*([^\s,;]+)"
)
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_IPV4_RE = re.compile(r"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)")
_DATA_URL_RE = re.compile(r"data:[^;,\s]+;base64,[A-Za-z0-9+/=]+", re.I)
_LONG_BASE64_RE = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{300,}={0,2}")
_PROTOCOL_REPLACEMENTS = {
    "TOOL_CALL": "ＴＯＯＬ＿ＣＡＬＬ",
    "NATURAL_LANGUAGE": "ＮＡＴＵＲＡＬ＿ＬＡＮＧＵＡＧＥ",
    "RESULTS_USED": "ＲＥＳＵＬＴＳ＿ＵＳＥＤ",
    "MIRROW:AFFECT": "ＭＩＲＲＯＷ：ＡＦＦＥＣＴ",
    "MIRROW:OPEN_LOOP": "ＭＩＲＲＯＷ：ＯＰＥＮ＿ＬＯＯＰ",
}
_STOP_WORDS = {
    "我", "你", "他", "她", "它", "我们", "你们", "他们", "的", "了", "是",
    "在", "和", "就", "都", "也", "还", "把", "被", "给", "让", "这", "那",
    "一个", "一下", "什么", "怎么", "哪", "吗", "呢", "吧", "啊", "想", "帮",
    "搜索", "搜", "找", "查", "记录", "对话", "收藏", "书柜",
}
_SOURCE_LABELS = {
    "conversation": "历史对话",
    "bookmarks": "收藏夹",
    "events": "重要事件",
    "diary": "日记",
    "calendar": "纪念日",
    "open_loops": "已结束的挂念",
    "experiences": "相关经历",
    "wander": "漫想经历",
    "essays": "随笔",
}


def sanitize_archive_text(value: Any, *, limit: Optional[int] = 2600) -> str:
    """Return bounded quoted evidence that cannot masquerade as live protocol."""
    text = str(value or "")
    try:
        from context_builder.text_utils import strip_internal_history_markers
        from tool_action_protocol import strip_tool_protocol_text

        text = strip_internal_history_markers(text)
        text = strip_tool_protocol_text(text)
    except Exception:
        pass
    text = _DATA_URL_RE.sub("[图片数据已省略]", text)
    text = _LONG_BASE64_RE.sub("[大字段已省略]", text)
    text = _BEARER_RE.sub("Bearer [已隐藏]", text)
    text = _SECRET_RE.sub(lambda m: f"{m.group(1)}=[已隐藏]", text)
    text = _IPV4_RE.sub("[IP已隐藏]", text)
    for marker, replacement in _PROTOCOL_REPLACEMENTS.items():
        text = re.sub(re.escape(marker), replacement, text, flags=re.I)
    text = "\n".join(_SPACE_RE.sub(" ", line).strip() for line in text.splitlines())
    text = "\n".join(line for line in text.splitlines() if line).strip()
    return text[:limit]


def _normalized(value: Any) -> str:
    text = str(value or "").casefold()
    text = re.sub(r"[\s\W_]+", "", text, flags=re.UNICODE)
    return text


def _excerpt_span(clean: str, terms: Iterable[str], limit: int, *, focus: Optional[int] = None) -> tuple[int, int]:
    if len(clean) <= limit:
        return 0, len(clean)
    folded = clean.casefold()
    positions = [folded.find(str(term).casefold()) for term in terms if str(term).strip()]
    positions = [position for position in positions if position >= 0]
    center = focus if focus is not None else min(positions) if positions else 0
    start = max(0, center - limit // 3)
    end = min(len(clean), start + limit)
    start = max(0, end - limit)
    return start, end


def focused_archive_excerpt(text: str, terms: Iterable[str], *, limit: int = 1200, focus: Optional[int] = None) -> str:
    """Center a bounded result on the first real match instead of window start."""
    clean = sanitize_archive_text(text, limit=max(limit * 4, limit))
    start, end = _excerpt_span(clean, terms, limit, focus=focus)
    excerpt = clean[start:end]
    if start:
        excerpt = "…" + excerpt
    if end < len(clean):
        excerpt += "…"
    return excerpt


def _query_terms(query: str) -> list[str]:
    """Extract useful terms while preserving Latin titles such as ``Hush``."""
    terms: list[str] = []
    seen: set[str] = set()

    def add(raw: str) -> None:
        term = str(raw or "").strip().casefold()
        if not term or term in _STOP_WORDS or term in seen:
            return
        if len(term) == 1 and not ("\u4e00" <= term <= "\u9fff"):
            return
        seen.add(term)
        terms.append(term)

    for match in _LATIN_RE.findall(query):
        add(match)
    try:
        import jieba

        for item in jieba.lcut(query, cut_all=False):
            add(item)
    except Exception:
        for item in re.findall(r"[\u4e00-\u9fff]{1,4}|[A-Za-z0-9_.-]{2,}", query):
            add(item)
    return terms[:16]


@dataclass
class SearchDocument:
    id: str
    source: str
    text: str
    date: str = ""
    session_id: str = ""
    role: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    @cached_property
    def normalized_text(self) -> str:
        return _normalized(self.text)

    @cached_property
    def content_hash(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()[:20]


@dataclass
class SearchHit:
    document: SearchDocument
    score: float
    tier: str
    matched_terms: list[str]
    semantic_score: Optional[float]
    fuzzy_score: float
    semantic_focus: Optional[int] = None

    def as_dict(self) -> dict[str, Any]:
        doc = self.document
        metadata = {key: value for key, value in doc.metadata.items() if key != 'message_spans'}
        if doc.source == 'conversation':
            start, end = _excerpt_span(doc.text, self.matched_terms, 1200, focus=self.semantic_focus)
            metadata['selected_source_message_ids'] = list(dict.fromkeys(
                mid for mid, left, right in doc.metadata.get('message_spans', [])
                if mid and left < end and right > start))
        return {
            "record_id": doc.id,
            "source": doc.source,
            "source_label": _SOURCE_LABELS.get(doc.source, doc.source),
            "date": doc.date,
            "session_id": doc.session_id,
            "role": doc.role,
            "content": focused_archive_excerpt(doc.text, self.matched_terms, focus=self.semantic_focus),
            "match_score": round(self.score, 1),
            "match_tier": self.tier,
            "matched_terms": self.matched_terms,
            "semantic_score": (
                round(self.semantic_score, 3) if self.semantic_score is not None else None
            ),
            "fuzzy_score": round(self.fuzzy_score, 1),
            **metadata,
        }


def _rows_to_conversation_documents(rows: Iterable[sqlite3.Row], *, exclude_text: str = '', cache=None) -> list[SearchDocument]:
    from context_builder.event_history_adapter import adapt_history_for_context

    # Resolve live domain facts and mixed legacy/new receipts before partitioning.
    projected = adapt_history_for_context([dict(row) for row in rows])
    excluded = _normalized(sanitize_archive_text(exclude_text, limit=None))
    if cache is not None:
        return cache.documents(projected, excluded)
    return _windows_for_clean_rows(
        ({**row, 'content': sanitize_archive_text(row.get('content'), limit=None)} for row in projected),
        excluded=excluded)


def _windows_for_clean_rows(rows, *, excluded='') -> list[SearchDocument]:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in rows:
        # Sanitize the whole message before splitting, so protocol/secret
        # boundaries cannot be broken into apparently harmless fragments.
        content = item['content']
        if not content or (excluded and excluded in _normalized(content)):
            continue
        key = (str(item.get("active_date") or ""), str(item.get("session_id") or ""))
        # Overlap preserves words and short phrases crossing a chunk boundary.
        # Every part retains the actual SQL message ID for attachment lookup.
        parts, left = [], 0
        while left < len(content):
            right = min(len(content), left + 900)
            parts.append((left, content[left:right]))
            if right == len(content):
                break
            left = right - 128
        for index, (offset, part) in enumerate(parts):
            groups.setdefault(key, []).append({**item, 'content': part,
                '_part_offset': offset, '_part_index': index + 1, '_part_count': len(parts)})

    documents: list[SearchDocument] = []
    labels = {"user": "人类伙伴", "assistant": "AI", "system": "系统事实"}
    # Two-message overlap catches facts split at a boundary without turning
    # the whole archive into thousands of near-duplicate result windows.
    window_size, max_chars = 10, 2600
    for (active_date, session_id), messages in groups.items():
        start = 0
        while start < len(messages):
            # Pack complete messages before advancing. Truncating a fixed ten-
            # message window used to silently lose its tail before the next stride.
            window, lines, size = [], [], 0
            for msg in messages[start:start + window_size]:
                part_label = f"（同条消息·第{msg['_part_index']}/{msg['_part_count']}段）" if msg['_part_count'] > 1 else ''
                line = f"[{labels.get(str(msg.get('role') or ''), 'AI')}{part_label}] {msg['content']}"
                line = sanitize_archive_text(line, limit=None)
                added = len(line) + bool(lines)
                if lines and size + added > max_chars:
                    break
                window.append(msg)
                lines.append(line)
                size += added
            first, last = window[0], window[-1]
            first_id = str(first.get("message_id") or first.get("id") or start)
            last_id = str(last.get("message_id") or last.get("id") or start + len(window) - 1)
            part_id = (f":parts:{first['_part_offset']}:{last['_part_offset']}"
                       if any(msg['_part_count'] > 1 for msg in window) else '')
            spans, offset = [], 0
            for msg, line in zip(window, lines):
                spans.append((str(msg.get('message_id') or ''), offset, offset + len(line)))
                offset += len(line) + 1
            documents.append(SearchDocument(
                id=f"conversation:{session_id}:{first_id}:{last_id}{part_id}",
                source="conversation",
                text=sanitize_archive_text("\n".join(lines)),
                date=active_date or str(first.get("timestamp") or "")[:10],
                session_id=session_id,
                role="conversation_window",
                metadata={"first_message_id": first_id, "last_message_id": last_id,
                          "message_spans": spans},
            ))
            if start + len(window) >= len(messages):
                break
            start += max(1, len(window) - 2)
    return documents


class BookshelfSearchService:
    """Search archive originals with lexical, fuzzy and cached semantic signals."""

    def __init__(self, db_path: str, *, cache_path: Optional[str] = None, embedder: Any = None,
                 query_instruction: str = ''):
        self.db_path = str(db_path)
        default_cache = str(Path(self.db_path).with_name("bookshelf_search_vectors.npz"))
        self.cache_path = cache_path or default_cache
        self._embedder = embedder
        self.query_instruction = query_instruction
        self._index_lock = threading.Lock()
        self._async_lock = asyncio.Lock()
        from .bookshelf_window_cache import ConversationWindowCache
        from .bookshelf_vector_cache import BookshelfVectorCache
        derived = Path(self.cache_path).with_suffix('.search.db')
        self._windows = ConversationWindowCache(derived)
        self._semantic_cache = BookshelfVectorCache(self.cache_path, derived)

    def _load_documents(self, sources: set[str], *, exclude_text: str = '') -> list[SearchDocument]:
        if not os.path.isfile(self.db_path):
            return []
        conn = sqlite3.connect(Path(self.db_path).resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
        conn.row_factory = sqlite3.Row
        docs: list[SearchDocument] = []
        try:
            if "conversation" in sources:
                columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(conversation_messages)")}
                event_col = "event_type" if "event_type" in columns else "'' AS event_type"
                calls_col = "tool_calls" if "tool_calls" in columns else "NULL AS tool_calls"
                rows = conn.execute(
                    "SELECT id, active_date, session_id, timestamp, role, content, message_id, "
                    f"{event_col}, {calls_col} FROM conversation_messages "
                    "ORDER BY active_date, session_id, timestamp, id"
                ).fetchall()
                docs.extend(_rows_to_conversation_documents(rows, exclude_text=exclude_text, cache=self._windows))
            if "bookmarks" in sources:
                rows = conn.execute(
                    "SELECT id, original_msg_id, session_id, original_timestamp, collected_by, "
                    "role, created, content FROM bookmarks ORDER BY created DESC"
                ).fetchall()
                for row in rows:
                    item = dict(row)
                    content = sanitize_archive_text(item.get("content"), limit=1800)
                    if not content and item.get("original_msg_id"):
                        fallback = conn.execute(
                            "SELECT content FROM conversation_messages WHERE message_id=? LIMIT 1",
                            (item["original_msg_id"],),
                        ).fetchone()
                        content = sanitize_archive_text(fallback[0] if fallback else "", limit=1800)
                    if content:
                        docs.append(SearchDocument(
                            id=f"bookmarks:{item['id']}", source="bookmarks", text=content,
                            date=str(item.get("original_timestamp") or item.get("created") or "")[:10],
                            session_id=str(item.get("session_id") or ""), role=str(item.get("role") or ""),
                            metadata={"bookmark_id": item["id"], "original_msg_id": item.get("original_msg_id", "")},
                        ))
            if "events" in sources:
                for row in conn.execute(
                    "SELECT id, date_string, event_text, emotion FROM important_events ORDER BY date_string"
                ).fetchall():
                    item = dict(row)
                    content = sanitize_archive_text(
                        f"{item.get('event_text', '')} {item.get('emotion', '')}", limit=1800
                    )
                    if content:
                        docs.append(SearchDocument(
                            id=f"events:{item['id']}", source="events", text=content,
                            date=str(item.get("date_string") or ""), metadata={"event_id": item["id"]},
                        ))
            if "diary" in sources:
                for row in conn.execute(
                    "SELECT id, date, content FROM diary_entries ORDER BY date"
                ).fetchall():
                    item = dict(row)
                    content = sanitize_archive_text(item.get("content"))
                    if content:
                        docs.append(SearchDocument(
                            id=f"diary:{item['id']}", source="diary", text=content,
                            date=str(item.get("date") or ""), metadata={"diary_id": item["id"]},
                        ))
        finally:
            conn.close()
        return docs

    def _get_embedder(self) -> Any:
        if self._embedder is None:
            from vector_embedder import get_global_embedder

            self._embedder = get_global_embedder()
        return self._embedder

    def _document_vectors(self, documents: list[SearchDocument]):
        with self._index_lock:
            return self._semantic_cache.matrix(documents, self._get_embedder())

    @staticmethod
    def _fuzzy(query: str, text: str) -> float:
        try:
            from rapidfuzz import fuzz

            return max(float(fuzz.token_set_ratio(query, text)), float(fuzz.partial_ratio(query, text)))
        except Exception:
            from difflib import SequenceMatcher

            return SequenceMatcher(None, query, text[: max(len(query) * 5, 200)]).ratio() * 100

    def _semantic_scores(self, documents: list[SearchDocument], query: str):
        """Score every tokenizer-sized passage; retain the winning location."""
        import numpy as np
        from memory_v2.semantic_text import FullTextEmbedder

        embedder = self._get_embedder()
        # The production embedder exposes its tokenizer; small injected test
        # embedders without a token limit can consume whole documents directly.
        splitter = FullTextEmbedder(embedder, '') if hasattr(embedder, '_ensure_model_loaded') else None
        self._semantic_cache.load()
        profile = ''
        if splitter:
            embedder._ensure_model_loaded()
            tokenizer = embedder.model.tokenizer
            profile = f'{type(tokenizer).__qualname__}:{getattr(tokenizer, "name_or_path", "")}:{embedder.model.max_seq_length}:1'
        passages, locations = [], []
        for index, doc in enumerate(documents):
            for part_index, (text, offset) in enumerate(self._semantic_cache.passages(doc, splitter, profile)):
                passages.append(SearchDocument(id=f'{doc.id}:semantic:{part_index}', source=doc.source, text=text))
                locations.append((index, offset))
        matrix = self._document_vectors(passages)
        query_parts = splitter.windows(query, prefix=self.query_instruction) if splitter else (query,)
        query_vectors = np.asarray(embedder.embed_texts([self.query_instruction + part for part in query_parts],
                                                         batch_size=32), dtype=np.float32)
        query_vectors /= np.maximum(np.linalg.norm(query_vectors, axis=1, keepdims=True), 1e-8)
        scores = matrix.dot(query_vectors.T).max(axis=1)
        best, focus = [None] * len(documents), [None] * len(documents)
        for (index, offset), score in zip(locations, scores):
            if best[index] is None or score > best[index]:
                best[index], focus[index] = float(score), offset
        return best, focus

    async def search(
        self,
        query: str,
        *,
        sources: Optional[set[str]] = None,
        limit: int = 5,
        min_score: float = 55.0,
        extra_documents: Optional[list[SearchDocument]] = None,
        exclude_text: str = "",
        date: str = "",
    ) -> dict[str, Any]:
        started = perf_counter()
        query = sanitize_archive_text(query, limit=300)
        selected_sources = (
            {"conversation", "bookmarks", "events", "diary"}
            if sources is None else set(sources)
        )
        documents = (list(await asyncio.to_thread(self._load_documents, selected_sources, exclude_text=exclude_text))
                     if selected_sources else [])
        current_ids = {doc.id for doc in documents}
        if 'conversation' in selected_sources:
            current_ids.update(self._windows.canonical_ids())
        documents.extend(extra_documents or [])
        if date:
            if len(date) == 7 and date[4] == "-":
                prefix = date + "-"
                documents = [doc for doc in documents if doc.date == date or doc.date.startswith(prefix)]
            else:
                documents = [doc for doc in documents if doc.date == date]
        # The current user message is persisted before tools run. Without this
        # exclusion, a search can rank its own request as an exact historical
        # match ("find Hush" -> the just-written "find Hush" line).
        excluded = _normalized(exclude_text)
        if excluded:
            documents = [
                doc for doc in documents
                if not (doc.source == "conversation" and excluded in doc.normalized_text)
            ]
        semantic_scores: list[Optional[float]] = [None] * len(documents)
        semantic_focus: list[Optional[int]] = [None] * len(documents)
        semantic_available = False
        loaded = perf_counter()
        async with self._async_lock:
            try:
                if selected_sources and os.path.isfile(self.db_path):
                    await asyncio.to_thread(self._semantic_cache.discard_missing, current_ids, selected_sources)
                if query and documents:
                    semantic_scores, semantic_focus = await asyncio.to_thread(self._semantic_scores, documents, query)
                    semantic_available = True
            except Exception as exc:
                logger.info("bookshelf semantic search unavailable: %s", type(exc).__name__)

        if not query or not documents:
            return {"hits": [], "semantic_available": False, "query": query}
        searched = perf_counter()
        result = await asyncio.to_thread(self._rank, documents, query, semantic_scores, semantic_focus,
                                         semantic_available, limit, min_score)
        logger.info('Bookshelf search: documents=%d hits=%d prepare=%.2fs semantic=%.2fs rank=%.2fs',
                    len(documents), len(result['hits']), loaded - started, searched - loaded, perf_counter() - searched)
        return result

    def _rank(self, documents, query, semantic_scores, semantic_focus, semantic_available, limit, min_score):
        normalized_query = _normalized(query)
        terms = _query_terms(query)
        latin_terms = [term for term in terms if _LATIN_RE.fullmatch(term)]
        normalized_terms = {term: _normalized(term) for term in terms}
        weights = {term: 2.0 if term in latin_terms or len(value) >= 4 else 1.0
                   for term, value in normalized_terms.items()}
        total_weight = max(sum(weights.values()), 1.0)
        scored: list[SearchHit] = []
        for index, doc in enumerate(documents):
            normalized_text = doc.normalized_text
            matched = [term for term, value in normalized_terms.items() if value in normalized_text]
            coverage = sum(weights[term] for term in matched) / total_weight
            named_coverage = (
                sum(1 for term in latin_terms if _normalized(term) in normalized_text) / len(latin_terms)
                if latin_terms else 0.0
            )
            exact = bool(normalized_query and normalized_query in normalized_text)
            fuzzy_score = self._fuzzy(query, doc.text)
            fuzzy_component = fuzzy_score / 100.0
            semantic = semantic_scores[index]
            semantic_component = max(0.0, min(1.0, ((semantic or 0.0) - 0.15) / 0.65))
            combined = 100.0 * (
                0.34 * coverage
                + 0.34 * semantic_component
                + 0.16 * fuzzy_component
                + 0.10 * float(exact)
                + 0.06 * named_coverage
            )
            if exact:
                combined = max(combined, 92.0)
            elif latin_terms and named_coverage >= 1.0 and coverage >= 0.55:
                combined = max(combined, 78.0)
            elif latin_terms and named_coverage >= 1.0 and coverage >= 0.30:
                combined = max(combined, 55.0 + (coverage - 0.30) * 45.0)
            elif coverage >= 0.66 or (semantic is not None and semantic >= 0.68):
                combined = max(combined, 70.0)
            combined = min(99.0, combined)
            if not matched and fuzzy_score < 35 and (semantic is None or semantic < 0.35):
                continue
            tier = "high" if combined >= 75 else ("possible" if combined >= min_score else "weak")
            scored.append(SearchHit(doc, combined, tier, matched, semantic, fuzzy_score,
                                    semantic_focus[index] if not matched else None))

        first_intent = any(word in query for word in ("第一次", "最早", "初次", "头一回"))
        if first_intent:
            scored.sort(key=lambda hit: (
                -(1 if latin_terms and all(term in hit.matched_terms for term in latin_terms) else 0),
                -(1 if hit.score >= min_score else 0),
                hit.document.date or "9999-99-99",
                -hit.score,
            ))
        else:
            scored.sort(key=lambda hit: (-hit.score, -(hit.semantic_score or 0) if hit.document.source == 'essays' else 0,
                                         hit.document.date or "9999-99-99"))

        deduped: list[SearchHit] = []
        seen: set[tuple[str, str, str]] = set()
        for hit in scored:
            key = ((hit.document.source, hit.document.id, "")
                   if hit.document.source in {"essays"} else
                   (hit.document.source, hit.document.date, hit.document.session_id))
            if key in seen:
                continue
            seen.add(key)
            deduped.append(hit)

        strong = [hit for hit in deduped if hit.score >= min_score]
        chosen = strong[: max(1, min(int(limit), 10))]
        used_weak_fallback = False
        if not chosen:
            chosen = deduped[: min(3, max(1, int(limit)))]
            used_weak_fallback = bool(chosen)
        return {
            "query": query,
            "hits": [hit.as_dict() for hit in chosen],
            "semantic_available": semantic_available,
            "used_weak_fallback": used_weak_fallback,
            "min_score": float(min_score),
        }


_services: dict[str, BookshelfSearchService] = {}


def get_bookshelf_search_service(db_path: str) -> BookshelfSearchService:
    key = os.path.abspath(str(db_path))
    if key not in _services:
        _services[key] = BookshelfSearchService(key)
    return _services[key]


__all__ = [
    "BookshelfSearchService", "SearchDocument", "SearchHit",
    "focused_archive_excerpt", "get_bookshelf_search_service", "sanitize_archive_text",
]
