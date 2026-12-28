"""Read-only event/thread retrieval for the isolated Memory V2 prototype."""

from __future__ import annotations

import json
import hashlib
import math
import re
import sqlite3
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterable, Literal, Mapping, Sequence

from .continuation_content import content_terms
from .day_settlement_lineage import (
    effective_event_thread_status_sql,
    has_event_thread_status_log,
)


SemanticScorer = Callable[[str, Sequence[str]], Sequence[float]]
RecallSortMode = Literal["relevance", "latest", "earliest"]
RecallDateBasis = Literal["calendar_date", "active_date"]

_LATIN_RE = re.compile(r"[a-z0-9][a-z0-9_.-]+", re.IGNORECASE)
_HAN_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_NORMALIZE_RE = re.compile(r"[\s\W_]+", re.UNICODE)
_HAS_ALNUM_RE = re.compile(r"[a-z0-9]", re.IGNORECASE)
_STOP_TERMS = frozenset(
    {
        "一个",
        "一下",
        "什么",
        "事情",
        "之前",
        "以前",
        "后来",
        "那次",
        "这个",
        "那个",
        "记得",
        "想起",
        "我们",
        "你们",
        "他们",
        "怎么",
        "为什么",
    }
)


@lru_cache(maxsize=32768)
def _normalized_text(text: str) -> str:
    return _NORMALIZE_RE.sub("", text.casefold())


def _normalized(value: Any) -> str:
    return _normalized_text(value if type(value) is str else str(value or ""))


def _character_grams(value: str) -> set[str]:
    # Chinese/non-Latin runs keep character overlap; English is compared as
    # words, not letter pairs crossing punctuation or word boundaries.
    grams: set[str] = set()
    for part in re.split(r'([a-z0-9][a-z0-9_.-]*)', str(value), flags=re.I):
        if re.fullmatch(r'[a-z0-9][a-z0-9_.-]*', part, flags=re.I):
            grams.add(part.casefold())
            continue
        normalized = _normalized(part)
        if len(normalized) == 1:
            grams.add(normalized)
        grams.update(normalized[i:i+2] for i in range(len(normalized)-1))
    return grams


def _term_matches(term: str, text: str) -> bool:
    """Keep complete English words/names distinct from incidental substrings."""
    if not re.search(r'[a-z0-9]', term, re.I):
        return _normalized(term) in _normalized(text)
    pattern = r'\s+'.join(re.escape(part) for part in term.strip().split())
    if re.match(r'[a-z0-9_]', term.strip(), re.I):
        pattern = r'(?<![a-z0-9_])' + pattern
    if re.search(r'[a-z0-9_]$', term.strip(), re.I):
        pattern += r'(?![a-z0-9_])'
    return bool(re.search(pattern, text, re.I))


def _field_match(term, fields, normalized_fields):
    if _HAS_ALNUM_RE.search(term):
        return any(_term_matches(term, field) for field in fields)
    key = _normalized(term)
    return bool(key) and key in normalized_fields


def _query_terms(value: str) -> tuple[str, ...]:
    terms: list[str] = []
    seen: set[str] = set()

    def add(raw: str) -> None:
        term = _normalized(raw)
        if not term or term in _STOP_TERMS or term in seen:
            return
        seen.add(term)
        terms.append(term)

    for item in _LATIN_RE.findall(value):
        add(item)
    for run in _HAN_RUN_RE.findall(value):
        if 1 < len(run) <= 6:
            add(run)
        if len(run) > 1:
            for index in range(len(run) - 1):
                add(run[index : index + 2])
    return tuple(terms[:32])


@lru_cache(maxsize=512)
def _word_query_terms(value: str) -> tuple[str, ...]:
    """Extract Latin tokens and meaningful segmented Han words instead of rolling pairs."""
    words = list(_LATIN_RE.findall(value.casefold()))
    for run in _HAN_RUN_RE.findall(value):
        meaningful = sorted(content_terms(run), key=lambda w: run.find(w))
        words.extend(meaningful)
    return tuple(dict.fromkeys(w for w in words if w not in _STOP_TERMS))[:32]


@lru_cache(maxsize=32768)
def _cached_grams(text: str) -> frozenset[str]:
    return frozenset(_character_grams(text.casefold()))


def _word_coverage(variant: str, matched: Sequence[str], fields: Sequence[str]) -> float:
    """Partition query grams into strong matched-word coverage and single-counted weak overlap."""
    total = _cached_grams(variant)
    if not total:
        return 0.0
    if matched:
        matched_grams = frozenset().union(*(_cached_grams(term) for term in matched))
        strong_count = len(total & matched_grams)
        remaining = total - matched_grams
    else:
        strong_count = 0
        remaining = total
    if remaining and fields:
        field_grams = tuple(_cached_grams(field) for field in fields if field)
        if len(field_grams) == 1:
            weak_count = len(remaining & field_grams[0])
        else:
            weak_count = sum(1 for gram in remaining if any(gram in fg for fg in field_grams))
    else:
        weak_count = 0
    return (strong_count + 0.42 * weak_count) / len(total)


_REREAD_ECHO_RE = re.compile(
    r"(?:重读|翻看|翻阅|回看|重温).{0,18}(?:日记|书签|收藏|旧记忆|旧记录|历史对话)"
)


def _word_overlap(
    variant: str,
    fields: Sequence[str],
    normalized: str,
    terms: Sequence[str],
) -> tuple[tuple[str, ...], float]:
    matched = tuple(term for term in terms if _field_match(term, fields, normalized))
    return matched, _word_coverage(variant, matched, fields)


def _rarity_terms(value: str) -> tuple[str, ...]:
    """Return explicit short terms only, never generated character grams."""

    terms: list[str] = []
    for raw in (*_LATIN_RE.findall(value), *_HAN_RUN_RE.findall(value)):
        term = _normalized(raw)
        if 2 <= len(term) <= 8 and term not in _STOP_TERMS and term not in terms:
            terms.append(term)
    return tuple(terms[:16])


def _fuzzy_ratio(query: str, text: str) -> float:
    try:
        from rapidfuzz import fuzz

        return max(
            float(fuzz.token_set_ratio(query, text)),
            float(fuzz.partial_ratio(query, text)),
        ) / 100.0
    except Exception:
        from difflib import SequenceMatcher

        window = text[: max(len(query) * 6, 240)]
        return SequenceMatcher(None, query, window).ratio()


_PLAN_STATUSES = frozenset(
    {"planned", "plan", "proposed", "tentative", "intent", "scheduled", "appointment"}
)


def _iso_date(value: str, field: str) -> str:
    clean = str(value or "").strip()
    if not clean:
        return ""
    try:
        date.fromisoformat(clean)
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO date") from exc
    return clean


@dataclass(frozen=True)
class RecallQuery:
    text: str
    variants: tuple[str, ...] = ()
    entity_terms: tuple[str, ...] = ()
    subject_ids: tuple[str, ...] = ()
    event_types: tuple[str, ...] = ()
    source_kinds: tuple[str, ...] = ()
    date_from: str = ""
    date_to: str = ""
    date_basis: RecallDateBasis = "calendar_date"
    sort_mode: RecallSortMode = "relevance"
    exclude_message_ids: tuple[str, ...] = ()
    exclude_active_dates: tuple[str, ...] = ()
    context_text: str = ""
    automatic: bool = False
    # Full dialogue nominates candidates. The automatic context ranking signal
    # has its own source boundary; it cannot independently admit a result.
    # None preserves the explicit-search calling contract.
    support_text: str | None = None
    exclude_document_ids: tuple[str, ...] = ()
    comparison_text: str = ""
    speaker_comparison_text: str = ""
    reply_reference: bool = False
    proximity_date: str = ""
    private_dialogue: bool = False
    requested_hours: tuple[int, ...] = ()
    required_report_hours: tuple[int, ...] = ()
    use_event_dates: bool = False
    compare_box_passages: bool = False
    skip_passage_event_ids: frozenset[str] = frozenset()
    located_box_id: str = ""
    located_box_reason: str = ""
    source_match_box_ids: tuple[str, ...] = ()
    exact_source_match: bool = False
    max_date: str = ""
    max_timestamp: str = ""

    def __post_init__(self) -> None:
        if not self.text.strip():
            raise ValueError("recall query text must not be empty")
        start = _iso_date(self.date_from, "date_from")
        end = _iso_date(self.date_to, "date_to")
        _iso_date(self.max_date, "max_date")
        if start and end and start > end:
            raise ValueError("date_from must not be after date_to")
        if self.date_basis not in {"calendar_date", "active_date"}:
            raise ValueError("date_basis must be calendar_date or active_date")
        if self.sort_mode not in {"relevance", "latest", "earliest"}:
            raise ValueError("sort_mode must be relevance, latest, or earliest")
        for value in self.exclude_active_dates:
            _iso_date(value, "exclude_active_dates")


@dataclass(frozen=True)
class RecallSourceAnchor:
    message_id: str
    span_start: int | None = None
    span_end: int | None = None
    span_digest: str = ""


@dataclass(frozen=True)
class RecallEventNode:
    """Source-backed timing and text; report time is never an occurrence fallback."""

    event_id: str
    summary: str
    occurred_at: str = ""
    reported_at: str = ""
    temporal_basis: str = ""
    time_precision: str = ""
    epistemic_status: str = ""
    source_message_ids: tuple[str, ...] = ()
    state_changes: tuple[dict, ...] = ()
    summary_contract: str = ""
    thread_id: str = ""
    activity_id: str = ""
    phase_index: int = 0


@dataclass(frozen=True)
class RecallRecollection:
    identity: str
    text: str
    source_message_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class RecallDocument:
    document_id: str
    event_ids: tuple[str, ...]
    source_message_ids: tuple[str, ...]
    summaries: tuple[str, ...]
    subject_ids: tuple[str, ...]
    participant_ids: tuple[str, ...]
    event_types: tuple[str, ...]
    facets: tuple[str, ...]
    source_kinds: tuple[str, ...]
    active_date_from: str
    active_date_to: str
    date_from: str
    date_to: str
    importance: float
    confidence: float
    source_anchors: tuple[RecallSourceAnchor, ...] = ()
    source_layer: str = "event"
    display_text: str = ""
    knower_ids: tuple[str, ...] = ()
    search_addenda: tuple[str, ...] = ()
    recurrence_label: str = ""
    recurrence_samples: tuple[tuple[str, str], ...] = ()
    recorded_music: tuple[dict, ...] = ()
    recurrence_members: tuple[str, ...] = ()
    reviewed_event_ids: tuple[str, ...] = ()
    reviewed_source_versions: tuple[tuple[str, str, bool], ...] = ()
    source_scope_ids: tuple[str, ...] = ()
    event_nodes: tuple[RecallEventNode, ...] = ()
    # Transient reading candidates are NOT members of this document's thread.
    reading_companions: tuple[RecallDocument, ...] = ()
    recollections: tuple[RecallRecollection, ...] = ()
    # Aligned with recurrence_samples; only producer-selected nodes belong to
    # each sample. Rendering never reverse-matches prose to recover identity.
    recurrence_sample_nodes: tuple[tuple[RecallEventNode, ...], ...] = ()
    topics: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    matched_event_ids: tuple[str, ...] = ()
    # Transient reading sections: stable source identity and complete text.
    # Search text/embeddings remain based on summaries and existing metadata.
    reading_sections: tuple[tuple[str, str], ...] = ()
    # Formal boxes can own disjoint slices of a shared message. Legacy events
    # use their original source anchors; an empty formal ownership is distinct.
    owned_source_parts: tuple[RecallSourceAnchor, ...] | None = None
    tool_receipts_only: bool = False
    is_reread_echo: bool = False

    @property
    def semantic_text(self) -> str:
        return "\n".join(self.summaries)

    @property
    def search_fields(self) -> tuple[str, ...]:
        return (*self.summaries, *self.topics, *self.keywords, *self.subject_ids,
                *self.participant_ids, *self.event_types, *self.facets,
                *self.source_scope_ids, *self.search_addenda)

    @property
    def search_text(self) -> str:
        return "\n".join(self.search_fields)


@dataclass(frozen=True)
class RecallHit:
    document: RecallDocument
    score: float
    lexical_score: float
    fuzzy_score: float
    semantic_score: float | None
    rarity_score: float
    direct_match: bool
    matched_terms: tuple[str, ...]
    context_score: float | None = None
    lexical_support_allowed: bool = True
    keyword_score: float = 0.0
    matched_keywords: tuple[str, ...] = ()
    topic_score: float | None = None
    contextual_reason: str = ""

    def safe_observation(self, rank: int) -> dict[str, Any]:
        """Return content-free diagnostics suitable for benchmark reports."""

        return {
            "rank": rank,
            "source_layer": self.document.source_layer,
            "event_count": len(self.document.event_ids),
            "source_count": len(self.document.source_message_ids),
            "date_from": self.document.date_from,
            "date_to": self.document.date_to,
            "active_date_from": self.document.active_date_from,
            "active_date_to": self.document.active_date_to,
            "score": round(self.score, 4),
            "lexical_score": round(self.lexical_score, 4),
            "fuzzy_score": round(self.fuzzy_score, 4),
            "rarity_score": round(self.rarity_score, 4),
            "direct_match": self.direct_match,
            "semantic_score": (
                round(self.semantic_score, 4)
                if self.semantic_score is not None
                else None
            ),
            "matched_term_count": len(self.matched_terms),
            "keyword_score": self.keyword_score,
            "matched_keyword_count": len(self.matched_keywords),
            "topic_score": self.topic_score,
            "reading_companion_count": len(self.document.reading_companions),
            "context_score": self.context_score,
            "lexical_support_allowed": self.lexical_support_allowed,
        }


@dataclass(frozen=True)
class RecallDecision:
    """One bounded shortlist decision retained for local diagnostics."""

    hit: RecallHit
    decision: Literal["selected", "eliminated"]
    reason: str


@dataclass(frozen=True)
class RecallResult:
    hits: tuple[RecallHit, ...]
    candidate_count: int
    semantic_available: bool
    semantic_status: str
    evaluated_count: int | None = None
    decisions: tuple[RecallDecision, ...] = ()
    candidate_counts_by_layer: tuple[tuple[str, int], ...] = ()
    evaluated_counts_by_layer: tuple[tuple[str, int], ...] = ()
    reading_seed_count: int = 0
    reading_candidate_count: int = 0
    reading_evaluated_count: int = 0


class CachedEmbeddingSemanticScorer:
    """In-memory cosine scorer; model/cache lifecycle remains outside recall authority."""

    def __init__(self, embedder: Any):
        self.embedder = embedder
        self._vectors: dict[str, Any] = {}

    @staticmethod
    def _key(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def __call__(self, query: str, texts: Sequence[str]) -> Sequence[float]:
        import numpy as np

        keys = [self._key(text) for text in texts]
        missing = [
            (key, text)
            for key, text in zip(keys, texts)
            if key not in self._vectors
        ]
        if missing:
            encoded = self.embedder.embed_texts(
                [text for _, text in missing],
                batch_size=32,
            )
            if len(encoded) != len(missing):
                raise ValueError("embedder returned the wrong document vector count")
            for (key, _), vector in zip(missing, encoded):
                value = np.asarray(vector, dtype=np.float32)
                self._vectors[key] = value / max(float(np.linalg.norm(value)), 1e-8)
        matrix = np.asarray([self._vectors[key] for key in keys], dtype=np.float32)
        query_vector = np.asarray(self.embedder.embed_text(query), dtype=np.float32)
        query_vector /= max(float(np.linalg.norm(query_vector)), 1e-8)
        return matrix.dot(query_vector).tolist()


class EventRecallIndex:
    """Build a small read model from immutable events and continuation threads."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        semantic_scorer: SemanticScorer | None = None,
        recollections_by_message_id: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
        source_reviews: Any = None,
        corpus_total: int | None = None,
        corpus_df_fn: Callable[[str], int] | None = None,
    ):
        self.db_path = str(db_path)
        self.semantic_scorer = semantic_scorer
        self.recollections_by_message_id = recollections_by_message_id or {}
        self.source_reviews = source_reviews
        self._corpus_total = corpus_total
        self._corpus_df_fn = corpus_df_fn

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        return connection

    def _load_documents(self) -> list[RecallDocument]:
        connection = self._connect()
        try:
            thread_status_sql = effective_event_thread_status_sql(
                "thread",
                status_log_available=has_event_thread_status_log(connection),
            )
            rows = connection.execute(
                f"""
                WITH active_thread_memberships AS (
                    SELECT membership.event_id, membership.thread_id
                    FROM thread_events membership
                    JOIN event_threads thread
                      ON thread.id = membership.thread_id
                    WHERE {thread_status_sql} = 'active'
                )
                SELECT e.*, t.id AS thread_id
                FROM events e
                LEFT JOIN active_thread_memberships te ON te.event_id = e.id
                LEFT JOIN event_threads t ON t.id = te.thread_id
                WHERE COALESCE(
                    (
                        SELECT status
                        FROM event_status_log status_log
                        WHERE status_log.event_id = e.id
                        ORDER BY status_log.created_at DESC, status_log.id DESC
                        LIMIT 1
                    ),
                    'active'
                ) = 'active'
                ORDER BY COALESCE(NULLIF(e.occurred_at, ''), e.reported_at), e.id
                """
            ).fetchall()
            if not rows:
                return []
            event_ids = [str(row["id"]) for row in rows]
            placeholders = ",".join("?" for _ in event_ids)
            source_map: dict[str, list[sqlite3.Row]] = {}
            for row in connection.execute(
                "SELECT s.*, b.content_digest AS encoded_digest "
                "FROM event_sources s JOIN events e ON e.id=s.event_id "
                "LEFT JOIN encoding_batch_sources b ON b.batch_id=e.batch_id AND b.message_id=s.message_id "
                f"WHERE s.event_id IN ({placeholders}) ORDER BY s.event_id, s.source_order",
                event_ids,
            ).fetchall():
                source_map.setdefault(str(row["event_id"]), []).append(row)
            participant_map: dict[str, list[str]] = {}
            for row in connection.execute(
                "SELECT event_id, participant_id, participant_order "
                f"FROM event_participants WHERE event_id IN ({placeholders}) "
                "ORDER BY event_id, participant_order",
                event_ids,
            ).fetchall():
                participant_map.setdefault(str(row["event_id"]), []).append(
                    str(row["participant_id"])
                )
        finally:
            connection.close()

        reviews = self.source_reviews.prepare(rows, source_map) if self.source_reviews is not None else {}
        grouped: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            thread_id = str(row["thread_id"] or "")
            key = f"event:{row['id']}"
            grouped.setdefault(key, []).append(row)

        from .state_changes import current_messages, validated_changes
        parsed_attributes: dict[str, dict] = {}
        all_changes = []
        for row in rows:
            eid = str(row["id"])
            raw_attrs = str(row["attributes_json"] or "{}")
            if eid in reviews:
                attrs = reviews[eid]["attributes"]
                if '"state_changes"' in raw_attrs:
                    all_changes.extend(json.loads(raw_attrs).get("state_changes", []))
            else:
                attrs = json.loads(raw_attrs)
                if "state_changes" in attrs:
                    all_changes.extend(attrs.get("state_changes", []))
            parsed_attributes[eid] = attrs
        authority_path = getattr(self.source_reviews, 'authority_path', None)
        progress_messages = current_messages(authority_path, all_changes)
        documents: list[RecallDocument] = []
        from .state_changes import search_text as progress_text
        from .recurrence import labels_from_attributes
        for document_id, event_rows in grouped.items():
            ids = [str(row["id"]) for row in event_rows]
            attributes = [parsed_attributes[eid] for eid in ids]
            attributes = [{**item, 'state_changes': validated_changes(
                item.get('state_changes', []), progress_messages,
                {r['message_id'] for r in source_map.get(str(row['id']), [])})}
                for row, item in zip(event_rows, attributes)]
            dates = sorted(
                {
                    str(row["calendar_date"] or "")
                    for row in event_rows
                    if row["calendar_date"]
                }
            )
            active_dates = sorted(
                {
                    str(row["active_date"] or "")
                    for row in event_rows
                    if row["active_date"]
                }
            )
            document_sources = [
                source
                for event_id in ids
                for source in source_map.get(event_id, [])
            ]
            anchor_by_message: dict[str, RecallSourceAnchor] = {}
            for source in document_sources:
                message_id = str(source["message_id"])
                anchor_by_message.setdefault(
                    message_id,
                    RecallSourceAnchor(
                        message_id=message_id,
                        span_start=(
                            int(source["span_start"])
                            if source["span_start"] is not None
                            else None
                        ),
                        span_end=(
                            int(source["span_end"])
                            if source["span_end"] is not None
                            else None
                        ),
                        span_digest=str(source["span_digest"] or ""),
                    ),
                )
            source_message_ids = tuple(anchor_by_message)
            recollections = ()
            if self.recollections_by_message_id:
                from .autobiographical import recollections_for_sources

                recollections = recollections_for_sources(
                    source_message_ids,
                    self.recollections_by_message_id,
                    limit=3,
                )
            recollection_texts = tuple(
                str(item.get("memory") or "").strip()
                for item in recollections
                if str(item.get("memory") or "").strip()
            )
            documents.append(
                RecallDocument(
                    document_id=document_id,
                    event_ids=tuple(ids),
                    source_message_ids=source_message_ids,
                    summaries=tuple(progress_text(reviews[row['id']]['summary'] if row['id'] in reviews
                                    else str(row["summary"]), item.get("state_changes", []))
                                    for row, item in zip(event_rows, attributes)),
                    subject_ids=tuple(
                        dict.fromkeys(str(row["subject_id"]) for row in event_rows)
                    ),
                    participant_ids=tuple(
                        dict.fromkeys(
                            participant
                            for event_id in ids
                            for participant in participant_map.get(event_id, [])
                        )
                    ),
                    event_types=tuple(
                        dict.fromkeys(str(row["event_type"]) for row in event_rows)
                    ),
                    facets=tuple(
                        dict.fromkeys(
                            str(facet)
                            for item in attributes
                            for facet in item.get("memory_facets", [])
                            if str(facet).strip()
                        )
                    ),
                    source_kinds=tuple(
                        dict.fromkeys(
                            str(source["source_kind"])
                            for event_id in ids
                            for source in source_map.get(event_id, [])
                        )
                    ),
                    active_date_from=active_dates[0] if active_dates else "",
                    tool_receipts_only=bool(document_sources) and all(
                        s['source_role'] == 'event' and s['source_event_type'] == 'tool_event' for s in document_sources),
                    is_reread_echo=(
                        not any(str(s["source_role"] or "") == "user" for s in document_sources)
                        and (
                            any(str(s["source_event_type"] or "") == "browse_bookmarks" for s in document_sources)
                            or any(
                                _REREAD_ECHO_RE.search(
                                    reviews[row["id"]]["summary"] if row["id"] in reviews else str(row["summary"] or "")
                                )
                                for row in event_rows
                            )
                        )
                    ),
                    active_date_to=active_dates[-1] if active_dates else "",
                    date_from=dates[0] if dates else "",
                    date_to=dates[-1] if dates else "",
                    importance=max(float(row["importance"]) for row in event_rows),
                    confidence=min(float(row["confidence"]) for row in event_rows),
                    source_anchors=tuple(anchor_by_message.values()),
                    owned_source_parts=tuple(
                        RecallSourceAnchor(part['source_message_id'], part['span_start'], part['span_end'], part['span_digest'])
                        for item in attributes for part in item.get('owned_source_parts', ())
                        if isinstance(part, dict) and isinstance(part.get('source_message_id'), str)
                        and isinstance(part.get('span_start'), int) and isinstance(part.get('span_end'), int)
                        and isinstance(part.get('span_digest'), str)
                    ) if any(item.get('source_parts_version') for item in attributes) else None,
                    display_text="" if any(eid in reviews for eid in ids) else "\n".join(recollection_texts),
                    recollections=() if any(eid in reviews for eid in ids) else tuple(
                        RecallRecollection(
                            f"diary:{item['date']}:{item['ordinal']}", str(item['memory']),
                            tuple(item.get('source_message_ids', ()))) for item in recollections),
                    search_addenda=recollection_texts,
                    recurrence_label=labels_from_attributes(attributes),
                    source_scope_ids=tuple(dict.fromkeys(
                        scope for item in attributes for scope in item.get("source_scope_ids", [])
                        if isinstance(scope, str) and scope.strip()
                    )),
                    recorded_music=tuple(record for item in attributes for record in item.get("recorded_music", [])
                                         if isinstance(record, dict)),
                    reviewed_event_ids=tuple(eid for eid in ids if eid in reviews),
                    reviewed_source_versions=tuple(dict.fromkeys(proof for eid in ids if eid in reviews
                                                                 for proof in reviews[eid]['sources'])),
                    topics=tuple(dict.fromkeys(str(item['topic']) for item in attributes if item.get('topic'))),
                    keywords=tuple(dict.fromkeys(str(word) for item in attributes for word in item.get('keywords', []) if word)),
                    event_nodes=tuple(
                        RecallEventNode(
                            event_id=str(row["id"]),
                            thread_id=str(row['thread_id'] or ''),
                            activity_id=(':'.join((str(row['active_date']),
                                str(source_map[str(row['id'])][0]['session_id']), str(item['formal_activity_id'])))
                                if item.get('formal_activity_id') and source_map.get(str(row['id'])) else ''),
                            phase_index=int(item.get('formal_phase_index') or 0),
                            state_changes=tuple(item.get('state_changes', [])),
                            summary=(reviews[row["id"]]["summary"] if row["id"] in reviews
                                     else str(row["summary"])),
                            occurred_at=str(row["occurred_at"] or ""),
                            reported_at=str(row["reported_at"] or ""),
                            temporal_basis=str(item.get("temporal_basis") or ""),
                            summary_contract=str(item.get('formal_box_version') or ''),
                            time_precision=str(item.get("time_precision") or ""),
                            epistemic_status=str(row["epistemic_status"] or ""),
                            source_message_ids=tuple(str(s["message_id"])
                                                     for s in source_map.get(str(row["id"]), [])),
                        )
                        for row, item in zip(event_rows, attributes)
                    ),
                )
            )
        return documents

    def load_documents(self) -> tuple[RecallDocument, ...]:
        """Expose the immutable read model for composite shadow indexes."""

        return tuple(self._load_documents())

    @staticmethod
    def _matches_filters(document: RecallDocument, query: RecallQuery) -> bool:
        if query.located_box_id and document.document_id != query.located_box_id:
            return False
        if document.document_id in query.exclude_document_ids:
            return False
        if query.exclude_message_ids and set(query.exclude_message_ids).intersection(
            document.source_message_ids
        ):
            return False
        if (
            document.source_layer == "conversation"
            and document.active_date_from == document.active_date_to
            and document.active_date_from in query.exclude_active_dates
        ):
            return False
        if query.subject_ids and not set(query.subject_ids).intersection(
            (*document.subject_ids, *document.participant_ids)
        ):
            return False
        if query.event_types and not set(query.event_types).intersection(
            (*document.event_types, *document.facets)
        ):
            return False
        if query.source_kinds and not set(query.source_kinds).intersection(
            document.source_kinds
        ):
            return False
        document_from = (
            document.active_date_from
            if query.date_basis == "active_date"
            else document.date_from
        )
        document_to = (
            document.active_date_to
            if query.date_basis == "active_date"
            else document.date_to
        )
        if query.use_event_dates and (query.date_from or query.date_to) and len(document.event_nodes) == 1:
            node = document.event_nodes[0]
            if node.occurred_at and node.temporal_basis in ('explicit_expression', 'contemporaneous_report'):
                from zoneinfo import ZoneInfo
                from .source_time import instant
                document_from = document_to = instant(node.occurred_at).astimezone(ZoneInfo('Asia/Shanghai')).date().isoformat()
        if query.date_from and document_to and document_to < query.date_from:
            return False
        if query.date_to and document_from and document_from > query.date_to:
            return False
        if query.date_from and query.required_report_hours:
            from zoneinfo import ZoneInfo
            from .source_time import instant
            if query.date_basis == "active_date" and query.date_from == query.date_to:
                from .material_routing import matches_active_period
                if not any(node.reported_at and
                           matches_active_period(node.reported_at, query.date_from, query.required_report_hours)
                           for node in document.event_nodes):
                    return False
            elif not any(
                node.reported_at
                and (local := instant(node.reported_at).astimezone(ZoneInfo('Asia/Shanghai'))).hour in query.required_report_hours
                and (query.date_from != query.date_to or local.date().isoformat() == query.date_from)
                for node in document.event_nodes
            ):
                return False
        if query.max_date:
            if document.active_date_from and document.active_date_from > query.max_date:
                return False
            if document.date_from and document.date_from > query.max_date:
                return False
            if document.event_nodes:
                from zoneinfo import ZoneInfo
                from .source_time import instant

                zone = ZoneInfo("Asia/Shanghai")

                def _node_within_date(node: RecallEventNode) -> bool:
                    reported_day = ""
                    if node.reported_at:
                        try:
                            reported_day = instant(node.reported_at).astimezone(zone).date().isoformat()
                        except (TypeError, ValueError):
                            reported_day = ""
                        if reported_day and reported_day > query.max_date:
                            return False
                    status = (node.epistemic_status or "").strip().casefold()
                    is_plan = status in _PLAN_STATUSES or "plan" in document.event_types
                    if not is_plan and node.occurred_at:
                        try:
                            occ_day = instant(node.occurred_at).astimezone(zone).date().isoformat()
                        except (TypeError, ValueError):
                            occ_day = ""
                        if occ_day and occ_day > query.max_date:
                            return False
                    return bool(reported_day or node.occurred_at or not document.date_from or document.date_from <= query.max_date)

                if not any(_node_within_date(node) for node in document.event_nodes):
                    return False
        if query.max_timestamp and document.event_nodes:
            from .source_time import instant

            try:
                cutoff_inst = instant(query.max_timestamp)
            except (TypeError, ValueError):
                cutoff_inst = None
            if cutoff_inst is not None:
                reported_times = []
                for node in document.event_nodes:
                    if not node.reported_at:
                        continue
                    try:
                        reported_times.append(instant(node.reported_at))
                    except (TypeError, ValueError):
                        continue
                if reported_times and all(ts > cutoff_inst for ts in reported_times):
                    return False
        return True

    def search(self, query: RecallQuery, *, limit: int = 5, _return_ranked_pool: bool = False) -> RecallResult:
        if limit <= 0:
            raise ValueError("recall result limit must be positive")
        documents = [
            document
            for document in self._load_documents()
            if self._matches_filters(document, query)
        ]
        semantic_scores: list[float | None] = [None] * len(documents)
        context_scores: list[float | None] = [None] * len(documents)
        topic_scores: list[float | None] = [None] * len(documents)
        semantic_available = False
        dated_summary_scores = {}
        semantic_status = "disabled"
        if documents and self.semantic_scorer is not None:
            try:
                primary_query = query.comparison_text or query.text
                doc_texts = [document.semantic_text for document in documents]
                score_docs = getattr(self.semantic_scorer, "score_documents", None)
                values = list(
                    score_docs(primary_query, doc_texts)
                    if callable(score_docs)
                    else self.semantic_scorer(primary_query, doc_texts)
                )
                if len(values) != len(documents):
                    raise ValueError("semantic scorer returned the wrong vector length")
                semantic_scores = [max(-1.0, min(1.0, float(value))) for value in values]
                if (query.automatic and query.private_dialogue and query.compare_box_passages
                        and query.date_from and query.date_from == query.date_to and not query.located_box_id):
                    dated_summary_scores = {doc.document_id: score for doc, score in zip(documents, semantic_scores)}
                if (query.automatic and query.date_from and query.date_from == query.date_to
                        and query.comparison_text and query.comparison_text != query.text):
                    # The day already restricts the pool. Preserve the speaker's
                    # whole question as corroboration of a plausible topic match.
                    plausible = [i for i, score in enumerate(semantic_scores) if score >= .50]
                    if plausible:
                        whole = self.semantic_scorer(query.text, [documents[i].semantic_text for i in plausible])
                        for i, score in zip(plausible, whole, strict=True):
                            semantic_scores[i] = max(semantic_scores[i], min(1., float(score)))
                if query.speaker_comparison_text and query.date_from == query.date_to and query.date_from:
                    # Speaker names appear in almost every box. They can confirm
                    # the original question's best match, but cannot nominate others.
                    leader = max(range(len(values)), key=values.__getitem__)
                    if semantic_scores[leader] >= .42:
                        named = self.semantic_scorer(query.speaker_comparison_text, [documents[leader].semantic_text])
                        semantic_scores[leader] = max(semantic_scores[leader], min(1., float(named[0])))
                semantic_available = True
                semantic_status = "ok"
            except Exception as exc:
                semantic_scores = [None] * len(documents)
                semantic_status = f"error:{type(exc).__name__}"

        thematic = [(i, '\n'.join((*d.topics, *d.keywords))) for i, d in enumerate(documents)
                    if d.topics or d.keywords]
        if semantic_available and thematic:
            try:
                thematic_texts = [text for _, text in thematic]
                thematic_query = query.comparison_text or query.text
                if hasattr(self.semantic_scorer, "score_cached"):
                    values = list(self.semantic_scorer.score_cached(thematic_query, thematic_texts, persist=True))
                else:
                    values = list(self.semantic_scorer(thematic_query, thematic_texts))
                if len(values) != len(thematic) or any(not math.isfinite(float(v)) for v in values):
                    raise ValueError('invalid topic scores')
                for (i, _), value in zip(thematic, values):
                    topic_scores[i] = max(-1., min(1., float(value)))
            except Exception:
                pass

        support_text = (query.support_text if query.support_text is not None
                        else ("" if query.automatic else query.context_text))
        if semantic_available and support_text:
            try:
                values = list(self.semantic_scorer(
                    support_text, [document.semantic_text for document in documents]))
                if len(values) != len(documents) or any(not math.isfinite(float(v)) for v in values):
                    raise ValueError('invalid context scores')
                context_scores = [max(-1., min(1., float(v))) for v in values]
            except Exception:
                pass  # The original question remains usable without its auxiliary context.

        query_variants = tuple(
            dict.fromkeys(
                text.strip() for text in (query.text, *query.variants) if text.strip()
            )
        )
        from .recall_occurrence import normalize_occurrences, occurrence_terms
        numbered = any(occurrence_terms(text) for text in query_variants)
        if numbered:
            query_variants = tuple(dict.fromkeys(normalize_occurrences(v) for v in query_variants))
        field_sets = [tuple(normalize_occurrences(f) for f in d.search_fields) if numbered
                      else d.search_fields for d in documents]
        # A separator survives normalization between independently authored fields.
        normalized_sets = ["\n".join(map(_normalized, fields)) for fields in field_sets]
        def _df_key(term: str) -> str:
            return term.casefold().strip() if _HAS_ALNUM_RE.search(term) else _normalized(term)

        def _dedup_terms(items: Iterable[str]) -> tuple[str, ...]:
            seen: set[str] = set()
            out: list[str] = []
            for item in items:
                dkey = _df_key(item)
                if dkey and dkey not in seen:
                    seen.add(dkey)
                    out.append(item)
            return tuple(out)

        pool_keywords = tuple(
            dict.fromkeys(
                kw
                for doc in documents
                for kw in doc.keywords
                if 2 <= len(_normalized(kw)) <= 12
                and _normalized(kw) not in _STOP_TERMS
            )
        )
        matched_pool_by_variant = {
            variant: tuple(kw for kw in pool_keywords if _term_matches(kw, variant))
            for variant in query_variants
        }
        known_pool_keyword_norms = {
            _normalized(kw)
            for kws in matched_pool_by_variant.values()
            for kw in kws
            if _normalized(kw)
        }
        variant_terms = {
            variant: _dedup_terms(
                (*occurrence_terms(variant), *_word_query_terms(variant), *matched_pool_by_variant[variant])
            )
            if numbered else _dedup_terms(
                (*_word_query_terms(variant), *matched_pool_by_variant[variant])
            )
            for variant in query_variants
        }
        variant_rarity_terms = {
            variant: tuple(dict.fromkeys((*_rarity_terms(variant), *_word_query_terms(variant), *matched_pool_by_variant[variant])))
            for variant in query_variants
        }
        entity_rarity_terms = tuple(
            dict.fromkeys(
                term
                for value in query.entity_terms
                for term in _rarity_terms(value)
            )
        )
        all_terms = tuple(
            dict.fromkeys(
                term
                for variant in query_variants
                for term in variant_rarity_terms[variant]
            )
            | dict.fromkeys(entity_rarity_terms)
        )
        use_corpus_df = self._corpus_df_fn is not None and not numbered
        total_documents = (
            max(1, len(documents), int(self._corpus_total or 0))
            if (self._corpus_total is not None and not numbered)
            else max(1, len(documents))
        )

        def doc_freq(term: str) -> int:
            if use_corpus_df:
                return min(total_documents, max(0, int(self._corpus_df_fn(term))))
            return sum(_field_match(term, fs, ns) for fs, ns in zip(field_sets, normalized_sets))

        document_frequency: dict[str, int] = {}
        for term in all_terms:
            dkey = _df_key(term)
            if dkey and dkey not in document_frequency:
                document_frequency[dkey] = doc_freq(term)
        # A short automatic utterance can be an acknowledgement rather than a
        # search expression. Keep its overlap for nomination and diagnostics,
        # but require semantic corroboration instead of an exact-substring pass.
        lexical_support_allowed = (not query.automatic or len(_normalized(query.text)) >= 4
            or _normalized(query.text) in {_normalized(t) for t in query.entity_terms})

        def rarity(term: str) -> float:
            # Normalised inverse document frequency is only a bounded tie-breaker.
            # It must never turn a non-match into a relevant candidate.
            dkey = _df_key(term)
            df = document_frequency.get(dkey)
            if df is None:
                df = document_frequency.get(_normalized(term), 0)
            numerator = math.log(
                (total_documents + 1) / (df + 1)
            )
            denominator = math.log(total_documents + 1)
            return numerator / denominator if denominator else 0.0

        hits: list[RecallHit] = []
        for index, document in enumerate(documents):
            fields, normalized = field_sets[index], normalized_sets[index]
            text = "\n".join(fields)
            best_lexical = 0.0
            best_fuzzy = 0.0
            best_rarity = 0.0
            best_terms: tuple[str, ...] = ()
            exact = False
            direct_match = False
            for variant_index, variant in enumerate(query_variants):
                normalized_query = _normalized(variant)
                terms = variant_terms[variant]
                matched, lexical = _word_overlap(variant, fields, normalized, terms)
                fuzzy = _fuzzy_ratio(variant, text)
                matched_rarity = max(
                    (
                        rarity(term)
                        for term in variant_rarity_terms[variant]
                        if _field_match(term, fields, normalized)
                    ),
                    default=0.0,
                )
                if (lexical, matched_rarity) > (best_lexical, best_rarity):
                    best_lexical = lexical
                    best_rarity = matched_rarity
                    best_terms = matched
                best_fuzzy = max(best_fuzzy, fuzzy)
                matched_exact = bool(normalized_query and _field_match(variant, fields, normalized))
                exact = exact or matched_exact
                if variant_index == 0:
                    direct_match = matched_exact

            entity_terms = tuple(
                term
                for term in (_normalized(value) for value in query.entity_terms)
                if term
            )
            entity_coverage = (
                sum(_field_match(term, fields, normalized) for term in entity_terms)
                / len(entity_terms)
                if entity_terms
                else 0.0
            )
            entity_rarity = max(
                (
                    rarity(term)
                    for term in entity_rarity_terms
                    if _field_match(term, fields, normalized)
                ),
                default=0.0,
            )
            best_rarity = max(best_rarity, 0.5 * entity_rarity)

            semantic = semantic_scores[index]
            from .recall_ranking import rank_signals
            score, keyword_score, matched_keywords = rank_signals(
                document, query, semantic, context_scores[index], best_lexical,
                direct_match=direct_match, lexical_allowed=lexical_support_allowed,
                thematic=topic_scores[index])
            score = min(1., score + .025 * best_rarity)
            contextual_reason = ''
            if query.automatic and document.source_layer in {'event', 'conversation'}:
                raw_evidence_terms = (
                    t for t in (*matched_keywords, *best_terms)
                    if len(_normalized(t)) >= 2 and _normalized(t) not in _STOP_TERMS
                )
                evidence_terms = _dedup_terms(raw_evidence_terms)
                for term in evidence_terms:
                    dkey = _df_key(term)
                    if dkey and dkey not in document_frequency:
                        document_frequency[dkey] = doc_freq(term)
                known_kw_set = {_normalized(t) for t in matched_keywords if _normalized(t)} | known_pool_keyword_norms
                rarity_map = {term: rarity(term) for term in evidence_terms if _normalized(term)}
                q_norm = _normalized(query.text)
                if 2 <= len(q_norm) <= 3 and q_norm not in rarity_map:
                    dkey = _df_key(q_norm)
                    if dkey and dkey not in document_frequency:
                        document_frequency[dkey] = doc_freq(q_norm)
                    rarity_map[q_norm] = rarity(q_norm)
                from .recall_ranking import _is_standalone_entity_occurrence, independent_evidence
                contextual_reason, strength = independent_evidence(
                    document, query, semantic, context_scores[index], evidence_terms,
                    rarity_map,
                    known_keywords=known_kw_set,
                    topic_terms=matched_keywords,
                    lexical=best_lexical,
                )
                if contextual_reason:
                    score = max(score, strength)
                if any(
                    len(_normalized(t)) == 2
                    and rarity_map.get(t, 0.) >= .60
                    and _is_standalone_entity_occurrence(t, query.text)
                    and _is_standalone_entity_occurrence(t, document.semantic_text)
                    for t in best_terms
                ):
                    score = min(1., score + .03)
                if query.proximity_date and document.date_to:
                    distance = abs((date.fromisoformat(query.proximity_date) -
                                    date.fromisoformat(document.date_to)).days)
                    score = min(1., score + .024 / (1.0 + distance / 7.0))
            if score <= .05:
                continue
            context_score = context_scores[index]
            hits.append(
                RecallHit(
                    document=document,
                    score=score,
                    lexical_score=best_lexical,
                    fuzzy_score=best_fuzzy,
                    semantic_score=semantic,
                    rarity_score=best_rarity,
                    direct_match=direct_match,
                    matched_terms=best_terms,
                    context_score=context_score,
                    lexical_support_allowed=lexical_support_allowed,
                    keyword_score=keyword_score, matched_keywords=matched_keywords,
                    topic_score=topic_scores[index],
                    contextual_reason=contextual_reason,
                )
            )
        if query.private_dialogue and semantic_available:
            from .recall_ranking import check_name_qualification
            hits = check_name_qualification(hits, query, self.semantic_scorer)
            if query.compare_box_passages:
                from .recall_ranking import check_box_passages
                check_box_passages(hits, query, self.semantic_scorer)
                if dated_summary_scores:
                    from .recall_ranking import check_dated_box
                    check_dated_box(hits, query.comparison_text or query.text, dated_summary_scores)
        if query.sort_mode == "latest":
            hits.sort(
                key=lambda hit: (
                    (
                        hit.document.active_date_to
                        if query.date_basis == "active_date"
                        else hit.document.date_to
                    )
                    or "",
                    hit.score,
                    hit.document.document_id,
                ),
                reverse=True,
            )
        elif query.sort_mode == "earliest":
            hits.sort(
                key=lambda hit: (
                    (
                        hit.document.active_date_from
                        if query.date_basis == "active_date"
                        else hit.document.date_from
                    )
                    or "9999-99-99",
                    -hit.score,
                    hit.document.document_id,
                )
            )
        else:
            hits.sort(
                key=lambda hit: (
                    -hit.score,
                    (
                        hit.document.active_date_from
                        if query.date_basis == "active_date"
                        else hit.document.date_from
                    )
                    or "9999-99-99",
                    hit.document.document_id,
                )
            )
        # A cognition theme already carries its page overview. Retain the
        # overview only when no matching theme contains it in full; distinct
        # themes from the same page remain independent candidates.
        covered = []
        for hit in hits:
            document = hit.document
            if document.source_layer != 'cognition':
                continue
            identity = document.document_id.split(':')[:3]
            body = document.display_text.partition('：')[2]
            if body and any(other.document.source_layer == 'cognition'
                    and other.document.document_id.split(':')[:3] == identity
                    and len(other.document.display_text.partition('：')[2]) > len(body)
                    and body in other.document.display_text.partition('：')[2]
                    for other in hits):
                covered.append(hit)
        if covered:
            covered_ids = {hit.document.document_id for hit in covered}
            hits = [hit for hit in hits if hit.document.document_id not in covered_ids]
        # Internal fusion groups eligible families before assigning output
        # seats. Public/simple-index retrieval retains its existing hard cap.
        if not _return_ranked_pool:
            from .recall_groups import group_hits
            hits = list(group_hits(hits, self._load_documents(), query))
        selected_limit = len(hits) if _return_ranked_pool else min(int(limit), 50)
        selected_hits = tuple(hits[:selected_limit])
        decision_limit = min(len(hits), max(10, selected_limit * 2))
        decisions = tuple(
            RecallDecision(
                hit=hit,
                decision="selected" if index < selected_limit else "eliminated",
                reason="selected_top_k" if index < selected_limit else "output_limit",
            )
            for index, hit in enumerate(hits[:decision_limit])
        ) + tuple(RecallDecision(hit=hit, decision='eliminated',
                                reason='cognition_context_already_included') for hit in covered)
        return RecallResult(
            hits=selected_hits,
            candidate_count=len(documents),
            semantic_available=semantic_available,
            semantic_status=semantic_status,
            evaluated_count=len(documents),
            decisions=decisions,
            candidate_counts_by_layer=tuple(
                sorted(
                    {
                        layer: sum(
                            document.source_layer == layer for document in documents
                        )
                        for layer in {document.source_layer for document in documents}
                    }.items()
                )
            ),
            evaluated_counts_by_layer=tuple(
                sorted(
                    {
                        layer: sum(
                            document.source_layer == layer for document in documents
                        )
                        for layer in {document.source_layer for document in documents}
                    }.items()
                )
            ),
        )


__all__ = [
    "EventRecallIndex",
    "CachedEmbeddingSemanticScorer",
    "RecallDocument",
    "RecallEventNode",
    "RecallDateBasis",
    "RecallDecision",
    "RecallHit",
    "RecallQuery",
    "RecallResult",
    "RecallSourceAnchor",
    "RecallSortMode",
    "SemanticScorer",
]
