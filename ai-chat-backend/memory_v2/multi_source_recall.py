"""Read-only candidate fusion across heterogeneous Memory V2 read models.

Event/thread and cognition summaries are the normal recall surface.  Raw
conversation windows remain a last-resort source fallback: they never compete
for the bounded summary shortlist, but can still be returned when no summary
view matched at all.  No source is promoted to a new fact authority.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import replace
from datetime import date
import re
from typing import Callable, Protocol, Sequence

from behavior_scheduler.bookshelf_search import sanitize_archive_text

from .conversation_source import ConversationMessage, ConversationSource
from .recall import (
    EventRecallIndex,
    RecallDocument,
    RecallDecision,
    RecallHit,
    RecallQuery,
    RecallResult,
    RecallSourceAnchor,
    SemanticScorer,
    _HAS_ALNUM_RE,
    _field_match,
    _normalized,
)


class RecallCandidateSelector(Protocol):
    def synchronize(self, documents: Sequence[RecallDocument]) -> bool: ...

    def invalidate(self) -> None: ...

    def select(
        self,
        documents: Sequence[RecallDocument],
        query: RecallQuery,
        *,
        limit: int,
    ) -> tuple[RecallDocument, ...]: ...


class _StaticRecallIndex(EventRecallIndex):
    """Use the shared ranker over an already-built source partition."""

    def __init__(
        self,
        db_path: str,
        documents: Sequence[RecallDocument],
        *,
        semantic_scorer: SemanticScorer | None = None,
        corpus_total: int | None = None,
        corpus_df_fn: Callable[[str], int] | None = None,
    ):
        super().__init__(
            db_path,
            semantic_scorer=semantic_scorer,
            corpus_total=corpus_total,
            corpus_df_fn=corpus_df_fn,
        )
        self.documents = tuple(documents)

    def _load_documents(self) -> list[RecallDocument]:
        return list(self.documents)


_EPISODIC_QUERY_RE = re.compile(
    r"那次|那回|哪次|当时|后来|发生|第一次|上次|有一次|哪一天|什么时候"
)
_COGNITION_QUERY_RE = re.compile(
    r"平时|通常|一般|习惯|偏好|喜不喜欢|爱不爱|怎么看|认为|了解我|什么样的人"
)
_PERIOD_QUERY_RE = re.compile(
    r"那天|那周|那个月|那阵子|一段时间|这段时间|最近几(?:天|周|月)"
    r"|一整天|整天|上周|这周|上个月|这个月|上季度|这季度|今年|去年|上半年|下半年"
    r"|(?:\d{1,2}|十[一二]?)月(?:份)?|过去(?:一|几)(?:周|个月|季度|年)"
)

_ALL_AGE_SEMANTIC_RESCUE_MIN_AGE_DAYS = 365
_ALL_AGE_SEMANTIC_RESCUE_LIMIT = 2


def _document_age_days(document: RecallDocument, reference_date: date | str) -> int | None:
    target = str(
        document.date_to
        or document.active_date_to
        or document.date_from
        or document.active_date_from
        or ""
    ).strip()
    if not target:
        return None
    try:
        ref = (
            reference_date
            if isinstance(reference_date, date)
            else date.fromisoformat(str(reference_date)[:10])
        )
        doc_day = date.fromisoformat(target[:10])
    except ValueError:
        return None
    return (ref - doc_day).days


def derive_memory_age_tier(document: RecallDocument, reference_date: date | str) -> str:
    """Derive a read-only age tier (hot/warm/cold/unknown); never filters or scales scores."""
    age_days = _document_age_days(document, reference_date)
    if age_days is None:
        return "unknown"
    if age_days <= 90:
        return "hot"
    if age_days <= 365:
        return "warm"
    return "cold"


def _explicit_other_subject_ids(query: RecallQuery) -> set[str]:
    """Return other-book subjects explicitly named by the retrieval query.

    Human is the fixed interlocutor and is always in scope.  Other people are
    admitted only by a registered name or alias in the current query envelope;
    recalled event text must never widen this set.
    """

    allowed = {"human"}
    texts = tuple(
        str(value or "").casefold()
        for value in (query.text, *query.variants)
        if str(value or "").strip()
    )
    try:
        from cognition.other_book import entities

        known = entities()
    except Exception:
        return allowed
    for subject_id, raw in known.items():
        if subject_id == "human" or not isinstance(raw, dict):
            continue
        names = (
            raw.get("name"),
            raw.get("preferred_name"),
            *(raw.get("aliases") if isinstance(raw.get("aliases"), list) else ()),
        )
        if any(
            (name := str(candidate or "").strip().casefold())
            and len(name) >= 2
            and any(name in text for text in texts)
            for candidate in names
        ):
            allowed.add(str(subject_id))
    return allowed


def _cognition_subject_is_in_scope(
    document: RecallDocument,
    allowed_other_subject_ids: set[str],
) -> bool:
    if document.source_layer != "cognition":
        return True
    domain = document.facets[0] if document.facets else ""
    if domain != "other":
        return True
    return bool(set(document.subject_ids).intersection(allowed_other_subject_ids))


def _cognition_hit_is_relevant(
    hit,
    query: RecallQuery,
    *,
    top_episodic_score: float,
) -> bool:
    """Keep the cognition lane independent without forcing a weak entry."""

    if hit.document.source_layer != "cognition":
        return True
    if _COGNITION_QUERY_RE.search(query.text) or hit.direct_match:
        return True
    if top_episodic_score > 0:
        return hit.score >= max(0.18, top_episodic_score * 0.72)
    # A cognition-only answer is valid when it still clears a modest absolute
    # relevance floor.  This rejects the ~0.05 generic tail observed on
    # unrelated episodic questions without requiring an event competitor.
    return hit.score >= 0.12


def _query_source_weight(layer: str, base: float, query: RecallQuery) -> float:
    """Use query shape only as a soft granularity preference, never a gate."""

    text = query.text
    episodic = bool(_EPISODIC_QUERY_RE.search(text))
    cognition = bool(_COGNITION_QUERY_RE.search(text))
    period = bool(_PERIOD_QUERY_RE.search(text))
    weight = base
    if episodic and not cognition and layer == "cognition":
        weight *= 0.55
    if cognition and not episodic:
        if layer == "cognition":
            weight = min(1.0, weight * 1.1)
        elif layer in {"event", "period"}:
            weight *= 0.85
        elif layer == "conversation":
            weight *= 0.65
    if period:
        if layer == "period":
            weight = 1.0
        elif layer == "event":
            weight *= 0.72
        elif layer == "conversation":
            weight *= 0.6
        elif layer == "cognition":
            weight *= 0.75
    return weight


def _chunk_long_message(
    content: str,
    *,
    target_chars: int = 400,
    overlap_chars: int = 80,
) -> list[tuple[int, int, str]]:
    """Split an oversized single message into overlapping, boundary-aligned chunks."""
    total = len(content)
    if total <= 450:
        return [(0, total, content)]

    pieces: list[tuple[int, int, str]] = []
    start = 0
    while start < total:
        hard_end = min(total, start + target_chars)
        if hard_end < total:
            window = content[start:hard_end]
            split_offset = -1
            for sep_re in (r"[。！？；;\n]", r"[，,]"):
                for match in re.finditer(sep_re, window):
                    if match.end() >= max(120, target_chars // 2):
                        split_offset = match.end()
            end = start + split_offset if split_offset > 0 else hard_end
        else:
            end = total
        chunk_text = content[start:end]
        if chunk_text.strip():
            pieces.append((start, end, chunk_text))
        if end >= total:
            break
        next_start = max(start + 1, end - overlap_chars)
        if next_start < end:
            tail_sep = re.search(r"[。！？；;\n，,]\s*", content[next_start:end])
            if tail_sep and next_start + tail_sep.end() < end:
                next_start += tail_sep.end()
        start = next_start
    return pieces


class ConversationWindowRecallIndex(EventRecallIndex):
    """Project exact raw-message windows into the shared recall ranker."""

    def __init__(
        self,
        source: ConversationSource,
        *,
        window_size: int = 6,
        stride: int = 4,
        semantic_scorer: SemanticScorer | None = None,
    ):
        if not 2 <= window_size <= 20:
            raise ValueError("conversation recall window_size must be within 2..20")
        if not 1 <= stride <= window_size:
            raise ValueError("conversation recall stride must be within 1..window_size")
        super().__init__(source.db_path, semantic_scorer=semantic_scorer)
        self.source = source
        self.window_size = window_size
        self.stride = stride

    def _load_documents(self) -> list[RecallDocument]:
        from .conversation_source import digest_text

        grouped: dict[tuple[str, str], list[ConversationMessage]] = defaultdict(list)
        for message in self.source.read_all():
            grouped[(message.active_date, message.session_id)].append(message)

        documents: list[RecallDocument] = []
        labels = {"user": "人类伙伴", "assistant": "AI"}
        for (active_date, session_id), messages in grouped.items():
            for message in messages:
                if len(message.content) <= 450:
                    continue
                speaker_tag = labels.get(message.role, message.role)
                subject = "human" if message.role == "user" else "k"
                msg_day = message.calendar_date or active_date
                for span_start, span_end, raw_slice in _chunk_long_message(message.content):
                    chunk_body = sanitize_archive_text(
                        f"[{speaker_tag}] {raw_slice}",
                        limit=len(raw_slice) + 32,
                    )
                    if not chunk_body:
                        continue
                    documents.append(
                        RecallDocument(
                            document_id=(
                                f"conversation:{session_id}:{message.message_id}:span:{span_start}:{span_end}"
                            ),
                            event_ids=(),
                            source_message_ids=(message.message_id,),
                            summaries=(chunk_body,),
                            subject_ids=(subject,),
                            participant_ids=(subject,),
                            event_types=((message.event_type,) if message.event_type else ()),
                            facets=("conversation",),
                            source_kinds=(message.source_kind,),
                            active_date_from=active_date,
                            active_date_to=active_date,
                            date_from=msg_day,
                            date_to=msg_day,
                            importance=0.35,
                            confidence=1.0,
                            source_anchors=(
                                RecallSourceAnchor(
                                    message_id=message.message_id,
                                    span_start=span_start,
                                    span_end=span_end,
                                    span_digest=digest_text(raw_slice),
                                ),
                            ),
                            source_layer="conversation",
                        )
                    )

            for start in range(0, len(messages), self.stride):
                window = messages[start : start + self.window_size]
                if not window:
                    continue
                first, last = window[0], window[-1]
                calendar_dates = sorted(
                    {message.calendar_date for message in window if message.calendar_date}
                )
                subjects = tuple(
                    dict.fromkeys(
                        "human" if message.role == "user" else "k"
                        for message in window
                    )
                )
                summaries = tuple(
                    sanitize_archive_text(
                        f"[{labels.get(message.role, message.role)}] {message.content[:450]}",
                        limit=500,
                    )
                    if len(message.content) > 450
                    else sanitize_archive_text(
                        f"[{labels.get(message.role, message.role)}] {message.content}",
                        limit=500,
                    )
                    for message in window
                )
                documents.append(
                    RecallDocument(
                        document_id=(
                            f"conversation:{session_id}:{first.message_id}:{last.message_id}"
                        ),
                        event_ids=(),
                        source_message_ids=tuple(
                            message.message_id for message in window
                        ),
                        summaries=summaries,
                        subject_ids=subjects,
                        participant_ids=subjects,
                        event_types=tuple(
                            dict.fromkeys(
                                message.event_type
                                for message in window
                                if message.event_type
                            )
                        ),
                        facets=("conversation",),
                        source_kinds=tuple(
                            dict.fromkeys(message.source_kind for message in window)
                        ),
                        active_date_from=active_date,
                        active_date_to=active_date,
                        date_from=calendar_dates[0] if calendar_dates else active_date,
                        date_to=calendar_dates[-1] if calendar_dates else active_date,
                        importance=0.35,
                        confidence=1.0,
                        source_anchors=tuple(
                            RecallSourceAnchor(message_id=message.message_id)
                            for message in window
                        ),
                        source_layer="conversation",
                    )
                )
                if start + self.window_size >= len(messages):
                    break
        return documents


class MultiSourceRecallIndex(EventRecallIndex):
    """Rank heterogeneous read models together, then remove overlapping raw windows."""

    def __init__(
        self,
        indexes: Sequence[EventRecallIndex],
        *,
        semantic_scorer: SemanticScorer | None = None,
        source_weights: dict[str, float] | None = None,
        candidate_selector: RecallCandidateSelector | None = None,
        candidate_limit_per_layer: int = 120,
        max_summary_hits: int = 20,
        max_conversation_hits: int = 2,
        max_cognition_hits: int = 3,
    ):
        if not indexes:
            raise ValueError("multi-source recall needs at least one index")
        super().__init__(indexes[0].db_path, semantic_scorer=semantic_scorer)
        self.indexes = tuple(indexes)
        if candidate_limit_per_layer < 30:
            raise ValueError("candidate_limit_per_layer must be at least 30")
        if not 1 <= max_summary_hits <= 20:
            raise ValueError("max_summary_hits must be within 1..20")
        if not 1 <= max_conversation_hits <= 10:
            raise ValueError("max_conversation_hits must be within 1..10")
        if not 1 <= max_cognition_hits <= 5:
            raise ValueError("max_cognition_hits must be within 1..5")
        self.candidate_selector = candidate_selector
        self.candidate_limit_per_layer = int(candidate_limit_per_layer)
        self.max_summary_hits = int(max_summary_hits)
        self.max_conversation_hits = int(max_conversation_hits)
        self.max_cognition_hits = int(max_cognition_hits)
        self.source_weights = {
            "event": 1.0,
            "conversation": 0.85,
            "period": 0.85,
            "cognition": 0.9,
            "group": 0.85,
            "legacy": 0.65,
            **(source_weights or {}),
        }
        if any(not 0 < float(value) <= 1 for value in self.source_weights.values()):
            raise ValueError("multi-source weights must be within (0, 1]")
        self._documents_cache: tuple[RecallDocument, ...] | None = None
        self._excluded_cached_layers: set[str] = set()
        self._documents_by_layer_cache: dict[str, tuple[RecallDocument, ...]] | None = None
        self._event_docs_by_mid: dict[str, tuple[RecallDocument, ...]] = {}
        self._layer_corpus_index: dict[str, tuple[tuple[tuple[str, ...], str], ...]] = {}
        self._layer_df_cache: dict[tuple[str, str], int] = {}

    def refresh(self) -> None:
        """Drop the materialized read model after an authoritative source advances."""

        self._documents_cache = None
        self._documents_by_layer_cache = None
        self._event_docs_by_mid = {}
        self._layer_corpus_index = {}
        self._layer_df_cache = {}
        if self.candidate_selector is not None:
            self.candidate_selector.invalidate()

    def exclude_cached_layer(self, layer: str) -> None:
        """Keep unaffected memories serving while a changed layer rebuilds."""
        self._excluded_cached_layers.add(layer)
        if self._documents_cache is not None:
            self._documents_cache = tuple(doc for doc in self._documents_cache if doc.source_layer != layer)
        if self._documents_by_layer_cache is not None:
            self._documents_by_layer_cache.pop(layer, None)
        self._layer_corpus_index.pop(layer, None)
        for key in [k for k in self._layer_df_cache if k[0] == layer]:
            self._layer_df_cache.pop(key, None)
        if layer == "event":
            self._event_docs_by_mid = {}
        if self.candidate_selector is not None:
            self.candidate_selector.invalidate()

    def _layer_document_frequency(self, layer: str, term: str) -> int:
        has_alnum = bool(_HAS_ALNUM_RE.search(term))
        norm = _normalized(term)
        if not norm:
            return 0
        cache_key = (layer, term.casefold().strip() if has_alnum else norm)
        cached = self._layer_df_cache.get(cache_key)
        if cached is not None:
            return cached
        corpus = self._layer_corpus_index.get(layer)
        if corpus is None:
            layer_docs = (self._documents_by_layer_cache or {}).get(layer, ())
            corpus = tuple(
                (doc.search_fields, "\n".join(map(_normalized, doc.search_fields)))
                for doc in layer_docs
            )
            self._layer_corpus_index[layer] = corpus
        if has_alnum:
            count = sum(1 for fields, ns in corpus if norm in ns and _field_match(term, fields, ns))
        else:
            count = sum(1 for _, ns in corpus if norm in ns)
        if len(self._layer_df_cache) >= 4096:
            self._layer_df_cache.clear()
        self._layer_df_cache[cache_key] = count
        return count

    def _load_documents(self) -> list[RecallDocument]:
        if self._documents_cache is not None:
            from .state_changes import cache_current
            if all(cache_current(self._documents_cache, index.source_reviews.authority_path)
                   and index.source_reviews.current(self._documents_cache)
                   for index in self.indexes if getattr(index, 'source_reviews', None) is not None):
                return list(self._documents_cache)
            self.refresh()
        documents: list[RecallDocument] = []
        seen: set[tuple[str, str]] = set()
        for index in self.indexes:
            for document in index.load_documents():
                if document.source_layer in self._excluded_cached_layers:
                    continue
                identity = (document.source_layer, document.document_id)
                if identity in seen:
                    continue
                seen.add(identity)
                documents.append(document)
        self._documents_cache = tuple(documents)
        by_layer: dict[str, list[RecallDocument]] = defaultdict(list)
        for document in self._documents_cache:
            by_layer[document.source_layer].append(document)
        self._documents_by_layer_cache = {
            layer: tuple(items) for layer, items in by_layer.items()
        }
        self._layer_corpus_index = {}
        self._layer_df_cache = {}
        docs_by_mid: dict[str, list[RecallDocument]] = defaultdict(list)
        for doc in self._documents_by_layer_cache.get("event", ()):
            for mid in doc.source_message_ids:
                docs_by_mid[mid].append(doc)
        self._event_docs_by_mid = {mid: tuple(items) for mid, items in docs_by_mid.items()}
        if self.candidate_selector is not None:
            self.candidate_selector.synchronize(self._documents_cache)
        return list(self._documents_cache)

    def search(self, query: RecallQuery, *, limit: int = 5) -> RecallResult:
        if limit <= 0:
            raise ValueError("recall result limit must be positive")
        expanded_limit = max(30, limit * 6)
        documents = self._load_documents()
        all_documents = documents
        by_layer = self._documents_by_layer_cache or {}
        candidate_count = sum(len(documents) for documents in by_layer.values())
        evaluated_count = 0
        evaluated_counts_by_layer: dict[str, int] = {}
        weighted_hits = []
        semantic_available = False
        semantic_statuses: list[str] = []
        for layer, documents in sorted(by_layer.items()):
            # Ordinary raw chat rows have no semantic event classification.
            # A planner-proposed event type is therefore an event-index hint,
            # never negative evidence against the conversation authority.
            layer_query = replace(
                query,
                event_types=(
                    ()
                    if layer in {"conversation", "cognition"}
                    else query.event_types
                ),
                source_kinds=(
                    () if layer == "cognition" else query.source_kinds
                ),
            )
            ranked_documents: Sequence[RecallDocument] = documents
            scoped = bool(layer_query.date_from or layer_query.date_to)
            if scoped:
                ranked_documents = tuple(doc for doc in documents if self._matches_filters(doc, layer_query))
            candidate_limit = max(self.candidate_limit_per_layer, expanded_limit * 4)
            if layer == "legacy" and len(by_layer) > 1:
                candidate_limit = min(candidate_limit, 30)
            if self.candidate_selector is not None and (not scoped or len(ranked_documents) > candidate_limit):
                ranked_documents = self.candidate_selector.select(
                    ranked_documents,
                    layer_query,
                    limit=candidate_limit,
                )
            if layer == 'event' and query.source_match_box_ids:
                missing = set(query.source_match_box_ids).difference(d.document_id for d in ranked_documents)
                ranked_documents = (*ranked_documents, *(d for d in documents if d.document_id in missing
                                                        and self._matches_filters(d, layer_query)))
            evaluated_count += len(ranked_documents)
            evaluated_counts_by_layer[layer] = len(ranked_documents)
            layer_index = _StaticRecallIndex(
                self.db_path,
                ranked_documents,
                # Raw chat is an authoritative lexical fallback, not an
                # embedding corpus.  Keeping it out of semantic scoring means
                # active-day appends do not churn the stable summary index.
                semantic_scorer=(
                    None if layer == "conversation" else self.semantic_scorer
                ),
                corpus_total=len(documents),
                corpus_df_fn=(
                    lambda term, _layer=layer: self._layer_document_frequency(_layer, term)
                ),
            )
            try:
                layer_result = layer_index.search(layer_query, limit=expanded_limit, _return_ranked_pool=True)
            except Exception as exc:
                semantic_statuses.append(f"{layer}:error:{type(exc).__name__}")
                continue
            semantic_available = semantic_available or layer_result.semantic_available
            semantic_statuses.append(f"{layer}:{layer_result.semantic_status}")
            weight = _query_source_weight(
                layer,
                float(self.source_weights.get(layer, 0.8)),
                query,
            )
            weighted_hits.extend(
                replace(hit, score=hit.score * weight)
                for hit in layer_result.hits
            )
        weighted_hits.sort(
            key=lambda hit: (
                -hit.score,
                -int(hit.direct_match),
                hit.document.date_from,
                hit.document.document_id,
            )
        )

        selected = []
        decisions: list[RecallDecision] = []
        # Legacy exact phrases must not crowd current sources out of even the
        # bounded decision pool. Keep score order within each provenance lane.
        if any(hit.document.source_layer in {"event", "period", "group", "conversation"}
               for hit in weighted_hits):
            weighted_hits.sort(key=lambda hit: hit.document.source_layer == "legacy")
        # Raw windows can outscore paraphrased summaries because they contain
        # exact surface words.  Inspect a broad, still-bounded pool so those
        # windows cannot push the source-backed event view outside the set we
        # consider for summary-first selection.
        # Each layer ranker has already bounded this pool. A global top-N
        # here would let repetitions hide independent memories before grouping.
        considered_hits = weighted_hits
        episodic_source_sets: list[tuple[str, set[str]]] = []
        selected_summary_count = 0
        selected_conversation_count = 0

        summary_hits = tuple(
            hit
            for hit in considered_hits
            if hit.document.source_layer != "conversation"
        )
        conversation_hits = tuple(
            hit
            for hit in considered_hits
            if hit.document.source_layer == "conversation"
        )
        if conversation_hits and self._event_docs_by_mid and "event" in by_layer:
            from .recall_admission import has_recall_support

            event_layer_query = replace(query, source_kinds=query.source_kinds)
            strong_raw = [
                conv_hit
                for conv_hit in conversation_hits
                if (not query.automatic or conv_hit.lexical_support_allowed)
                and (
                    conv_hit.direct_match
                    or conv_hit.lexical_score >= 0.40
                    or (
                        conv_hit.lexical_score >= 0.20
                        and conv_hit.rarity_score >= 0.65
                        and (any(len(t) >= 3 for t in conv_hit.matched_terms) or len(conv_hit.matched_terms) >= 2)
                    )
                    or conv_hit.contextual_reason == "exact_rare_lexical"
                )
            ][:6]
            if strong_raw:
                summary_list = list(summary_hits)
                summary_idx_by_doc_id = {
                    h.document.document_id: idx
                    for idx, h in enumerate(summary_list)
                    if h.document.source_layer == "event"
                }
                rescued_pairs: list[tuple[RecallDocument, RecallHit]] = []
                rescued_doc_ids: set[str] = set()
                seen_bridged_doc_ids: set[str] = set()
                changed = False
                for conv_hit in strong_raw:
                    bridge_score = min(0.88, conv_hit.score * 0.92)
                    target_mids = conv_hit.document.source_message_ids
                    if len(conv_hit.document.summaries) == len(conv_hit.document.source_message_ids):
                        matching_mids = []
                        for line, mid in zip(
                            conv_hit.document.summaries,
                            conv_hit.document.source_message_ids,
                        ):
                            norm_line = _normalized(line)
                            if conv_hit.direct_match and _field_match(query.text, (line,), norm_line):
                                matching_mids.append(mid)
                            elif (
                                not conv_hit.direct_match
                                and conv_hit.matched_terms
                                and any(_field_match(term, (line,), norm_line) for term in conv_hit.matched_terms)
                            ):
                                matching_mids.append(mid)
                        if matching_mids:
                            target_mids = tuple(matching_mids)
                    for mid in target_mids:
                        for doc in self._event_docs_by_mid.get(mid, ()):
                            if doc.document_id in seen_bridged_doc_ids:
                                continue
                            seen_bridged_doc_ids.add(doc.document_id)
                            if not self._matches_filters(doc, event_layer_query):
                                continue
                            existing_idx = summary_idx_by_doc_id.get(doc.document_id)
                            if existing_idx is not None:
                                existing = summary_list[existing_idx]
                                if has_recall_support(existing):
                                    continue
                                summary_list[existing_idx] = replace(
                                    existing,
                                    score=max(existing.score, bridge_score),
                                    lexical_score=max(
                                        existing.lexical_score, conv_hit.lexical_score
                                    ),
                                    direct_match=existing.direct_match,
                                    matched_terms=tuple(
                                        dict.fromkeys(
                                            (*existing.matched_terms, *conv_hit.matched_terms)
                                        )
                                    ),
                                    contextual_reason=(
                                        existing.contextual_reason or "verbatim_source_match"
                                    ),
                                )
                                changed = True
                            elif len(rescued_pairs) < 3 and doc.document_id not in rescued_doc_ids:
                                rescued_doc_ids.add(doc.document_id)
                                rescued_pairs.append((doc, conv_hit))
                if rescued_pairs:
                    sem_scores: Sequence[float] | None = None
                    if self.semantic_scorer is not None:
                        try:
                            scored = self.semantic_scorer(
                                query.text,
                                [doc.semantic_text for doc, _ in rescued_pairs],
                            )
                            if len(scored) == len(rescued_pairs):
                                sem_scores = scored
                        except Exception:
                            sem_scores = None
                    for idx, (doc, conv_hit) in enumerate(rescued_pairs):
                        sem = float(sem_scores[idx]) if sem_scores is not None else None
                        summary_list.append(
                            RecallHit(
                                document=doc,
                                score=min(0.88, conv_hit.score * 0.92),
                                lexical_score=conv_hit.lexical_score,
                                fuzzy_score=conv_hit.fuzzy_score,
                                semantic_score=sem,
                                rarity_score=conv_hit.rarity_score,
                                direct_match=False,
                                matched_terms=conv_hit.matched_terms,
                                contextual_reason="verbatim_source_match",
                            )
                        )
                    changed = True
                if changed:
                    has_current = bool(conversation_hits) or any(
                        h.document.source_layer in {"event", "period", "group"}
                        for h in summary_list
                    )
                    summary_list.sort(
                        key=lambda hit: (
                            hit.document.source_layer == "legacy" and has_current,
                            -hit.score,
                            -int(hit.direct_match),
                            hit.document.date_from,
                            hit.document.document_id,
                        )
                    )
                    summary_hits = tuple(summary_list)

        # The first pass is summary-only.  Event/period and cognition are two
        # bounded lanes: neither may erase the other merely because their raw
        # score scales differ.  Other-book cognition also has an explicit
        # entity gate derived only from the query envelope.
        allowed_other_subject_ids = _explicit_other_subject_ids(query)
        top_episodic_score = max(
            (
                hit.score
                for hit in summary_hits
                if hit.document.source_layer in {"event", "period"}
            ),
            default=0.0,
        )
        eligible_summary_hits: list = []
        pre_eliminated: dict[tuple[str, str], str] = {}
        # One unresolved referent warrants one best supporting episode.
        # Other boxes can still enter on the current message's own evidence.
        best_antecedent = max((hit for hit in summary_hits
                               if hit.contextual_reason == 'dated_dialogue_reference'),
                              key=lambda hit: (hit.semantic_score, hit.context_score), default=None)
        time_matched = any(hit.contextual_reason == 'dated_time_of_day' for hit in summary_hits)
        from .recall_occurrence import conflicting_occurrences
        other_occurrences = conflicting_occurrences(query.text, summary_hits) if query.automatic else set()
        has_current_history = any(
            hit.document.source_layer in {"event", "period", "group", "conversation"}
            for hit in considered_hits
        )
        secondary_count = 0
        all_age_rescue_count = 0
        exact_rare_lexical_count = 0
        rejected_insufficient_hits: list[RecallHit] = []
        for hit in summary_hits:
            layer = hit.document.source_layer
            source_ids = set(hit.document.source_message_ids)
            identity = (layer, hit.document.document_id)
            if (time_matched and layer == 'event' and hit.semantic_score is not None
                    and hit.semantic_score < .40 and not hit.direct_match and not hit.contextual_reason):
                pre_eliminated[identity] = 'time_matched_episode_preferred'
                continue
            if hit.contextual_reason == 'dated_dialogue_reference' and hit is not best_antecedent:
                from .recall_admission import has_recall_support
                if not has_recall_support(replace(hit, contextual_reason='')):
                    pre_eliminated[identity] = 'better_dialogue_reference'
                    continue
            if hit.document.document_id in other_occurrences:
                pre_eliminated[identity] = 'different_numbered_occurrence'
                continue
            level = 'strong'
            if query.automatic:
                from .recall_admission import recall_support_reason
                level, reason = recall_support_reason(hit)
                if level == 'none':
                    pre_eliminated[identity] = reason
                    if reason == 'insufficient_query_support':
                        rejected_insufficient_hits.append(hit)
                    continue
                if hit.contextual_reason == 'exact_rare_lexical':
                    if exact_rare_lexical_count >= 3:
                        pre_eliminated[identity] = 'exact_rare_lexical_limit'
                        continue
                    exact_rare_lexical_count += 1
            if layer == "legacy" and has_current_history:
                pre_eliminated[identity] = "current_source_preferred_over_legacy"
                continue
            if not _cognition_subject_is_in_scope(
                hit.document, allowed_other_subject_ids
            ):
                pre_eliminated[identity] = "cognition_entity_not_in_scope"
                continue
            if not _cognition_hit_is_relevant(
                hit, query, top_episodic_score=top_episodic_score
            ):
                pre_eliminated[identity] = "cognition_lane_not_relevant"
                continue
            if layer in {"event", "period", "group"}:
                duplicate = False
                for previous_layer, previous in episodic_source_sets:
                    # Separate event nodes can own different parts of one raw
                    # utterance. Shared raw parents are not duplicate events.
                    if layer == previous_layer == 'event':
                        continue
                    if layer == previous_layer == 'period':
                        continue
                    intersection = len(source_ids.intersection(previous))
                    if not intersection:
                        continue
                    # Period items deliberately contain their event sources, so
                    # subset overlap is the useful duplicate signal here.
                    overlap = intersection / max(1, min(len(source_ids), len(previous)))
                    if overlap >= 0.5:
                        duplicate = True
                        break
                if duplicate:
                    pre_eliminated[identity] = "overlapping_source_evidence"
                    continue
            if query.automatic and level == 'secondary':
                if secondary_count < 4:
                    secondary_count += 1
                else:
                    age_days = (
                        _document_age_days(hit.document, query.proximity_date)
                        if (
                            layer == 'event'
                            and all_age_rescue_count < _ALL_AGE_SEMANTIC_RESCUE_LIMIT
                            and query.proximity_date
                        )
                        else None
                    )
                    if age_days is not None and age_days > _ALL_AGE_SEMANTIC_RESCUE_MIN_AGE_DAYS:
                        hit = replace(hit, contextual_reason='all_age_semantic_rescue')
                        all_age_rescue_count += 1
                    else:
                        pre_eliminated[identity] = 'secondary_candidate_limit'
                        continue
            if layer in {"event", "period", "group"} and source_ids:
                episodic_source_sets.append((layer, source_ids))
            eligible_summary_hits.append(hit)

        from .recall_groups import group_hits
        eligible_summary_hits = list(group_hits(eligible_summary_hits, all_documents, query))
        decisions.extend(RecallDecision(hit, 'eliminated',
            pre_eliminated[(hit.document.source_layer, hit.document.document_id)])
            for hit in summary_hits
            if (hit.document.source_layer, hit.document.document_id) in pre_eliminated)

        summary_cap = min(limit, self.max_summary_hits)
        episodic_hits = [
            hit for hit in eligible_summary_hits
            if hit.document.source_layer in {"event", "period"}
        ]
        cognition_hits = [
            hit for hit in eligible_summary_hits
            if hit.document.source_layer == "cognition"
        ]
        chosen: set[tuple[str, str]] = set()
        if summary_cap == 1 and eligible_summary_hits:
            first = eligible_summary_hits[0]
            chosen.add((first.document.source_layer, first.document.document_id))
        elif summary_cap >= 2:
            # Give each genuinely matching lane one seat before global fill.
            for lane in (episodic_hits, cognition_hits):
                if lane:
                    first = lane[0]
                    chosen.add((first.document.source_layer, first.document.document_id))
        cognition_count = sum(
            layer == "cognition" for layer, _document_id in chosen
        )
        for hit in eligible_summary_hits:
            if len(chosen) >= summary_cap:
                break
            identity = (hit.document.source_layer, hit.document.document_id)
            if identity in chosen:
                continue
            if (
                hit.document.source_layer == "cognition"
                and cognition_count >= self.max_cognition_hits
            ):
                continue
            chosen.add(identity)
            if hit.document.source_layer == "cognition":
                cognition_count += 1

        for hit in eligible_summary_hits:
            identity = (hit.document.source_layer, hit.document.document_id)
            if identity in chosen:
                selected.append(hit)
                selected_summary_count += 1
                decisions.append(RecallDecision(hit, "selected", "selected_top_k"))
                continue
            reason = pre_eliminated.get(identity)
            if reason is None:
                if (
                    hit.document.source_layer == "cognition"
                    and sum(
                        layer == "cognition" for layer, _document_id in chosen
                    ) >= self.max_cognition_hits
                ):
                    reason = "source_layer_limit"
                else:
                    reason = "output_limit"
            decisions.append(RecallDecision(hit, "eliminated", reason))

        remaining_summary_slots = max(0, summary_cap - len(selected))
        if query.automatic and rejected_insufficient_hits and remaining_summary_slots > 0:
            from .recall_admission import select_weak_fallback_hits

            weak_hits = select_weak_fallback_hits(
                query,
                summary_hits,
                rejected_insufficient_hits,
                existing_selected=selected,
                max_hits=min(2, remaining_summary_slots),
            )
            if weak_hits:
                weak_identities = {
                    (h.document.source_layer, h.document.document_id)
                    for h in weak_hits
                }
                decisions = [
                    d
                    for d in decisions
                    if (d.hit.document.source_layer, d.hit.document.document_id) not in weak_identities
                ]
                for weak_hit in weak_hits:
                    selected.append(weak_hit)
                    selected_summary_count += 1
                    decisions.append(RecallDecision(weak_hit, "selected", "weak_evidence_fallback"))

        if selected:
            decision_budget = max(40, limit * 8)
            max_eliminated = max(0, decision_budget - len(selected))
            already_eliminated = sum(1 for item in decisions if item.decision != "selected")
            remaining_eliminated = max(0, max_eliminated - already_eliminated)
            if remaining_eliminated > 0 and conversation_hits:
                # When an event/thread and a raw window point to substantially
                # the same source, the narrative memory is the context candidate
                # and the raw window remains only a possible evidence source.
                summary_source_sets = [
                    set(hit.document.source_message_ids)
                    for hit in considered_hits
                    if hit.document.source_layer in {"event", "period"}
                    and hit.document.source_message_ids
                ]
                summary_sizes = [len(s) for s in summary_source_sets]
                mid_to_summaries: dict[str, list[int]] = defaultdict(list)
                for idx, summary_sources in enumerate(summary_source_sets):
                    for mid in summary_sources:
                        mid_to_summaries[mid].append(idx)
                for hit in conversation_hits[:remaining_eliminated]:
                    mids = set(hit.document.source_message_ids)
                    reason = "raw_reserved_for_source_fallback"
                    if mids and mid_to_summaries:
                        overlap_counts = Counter(
                            idx
                            for mid in mids
                            for idx in mid_to_summaries.get(mid, ())
                        )
                        len_hit = len(mids)
                        if any(
                            inter / max(1, len_hit + summary_sizes[idx] - inter) >= 0.5
                            for idx, inter in overlap_counts.items()
                        ):
                            reason = "overlapping_source_evidence"
                    decisions.append(
                        RecallDecision(
                            hit=hit,
                            decision="eliminated",
                            reason=reason,
                        )
                    )
        else:
            # No summary view matched.  Return a tiny set of disjoint raw
            # windows so evidence expansion can still expose authoritative
            # source text without making raw chat the ordinary memory format.
            def _raw_span_keys(doc):
                anchors = getattr(doc, "source_anchors", ()) or ()
                span_keys = set()
                whole_ids = set()
                for anc in anchors:
                    if anc.span_start is not None and anc.span_end is not None:
                        span_keys.add((anc.message_id, anc.span_start, anc.span_end))
                    else:
                        whole_ids.add(anc.message_id)
                for mid in doc.source_message_ids:
                    if not any(sk[0] == mid for sk in span_keys):
                        whole_ids.add(mid)
                return span_keys, whole_ids

            def _spans_overlap(a_spans, a_wholes, b_spans, b_wholes) -> bool:
                if a_wholes.intersection(b_wholes):
                    return True
                if a_wholes.intersection(mid for mid, _, _ in b_spans):
                    return True
                if b_wholes.intersection(mid for mid, _, _ in a_spans):
                    return True
                for mid_a, s_a, e_a in a_spans:
                    for mid_b, s_b, e_b in b_spans:
                        if mid_a == mid_b and min(e_a, e_b) > max(s_a, s_b):
                            return True
                return False

            raw_source_sets: list[tuple[set[tuple[str, int, int]], set[str]]] = []
            for hit in conversation_hits:
                if query.automatic:
                    from .recall_admission import has_recall_support
                    if not has_recall_support(hit):
                        decisions.append(RecallDecision(hit, 'eliminated', 'insufficient_query_support'))
                        continue
                cur_spans, cur_wholes = _raw_span_keys(hit.document)
                if any(_spans_overlap(cur_spans, cur_wholes, prev_s, prev_w) for prev_s, prev_w in raw_source_sets):
                    decisions.append(
                        RecallDecision(
                            hit=hit,
                            decision="eliminated",
                            reason="overlapping_source_evidence",
                        )
                    )
                    continue
                if (
                    len(selected) < limit
                    and selected_conversation_count
                    < min(limit, self.max_conversation_hits)
                ):
                    selected.append(hit)
                    selected_conversation_count += 1
                    if cur_spans or cur_wholes:
                        raw_source_sets.append((cur_spans, cur_wholes))
                    decisions.append(
                        RecallDecision(
                            hit=hit,
                            decision="selected",
                            reason="raw_only_source_fallback",
                        )
                    )
                else:
                    decisions.append(
                        RecallDecision(
                            hit=hit,
                            decision="eliminated",
                            reason="source_layer_limit",
                        )
                    )
        decision_budget = max(40, limit * 8)
        selected_decisions = [item for item in decisions if item.decision == "selected"]
        eliminated_decisions = [item for item in decisions if item.decision != "selected"]
        decisions = selected_decisions + eliminated_decisions[:max(0, decision_budget - len(selected_decisions))]
        return RecallResult(
            hits=tuple(selected),
            candidate_count=candidate_count,
            semantic_available=semantic_available,
            semantic_status=";".join(semantic_statuses) or "unavailable",
            evaluated_count=evaluated_count,
            decisions=tuple(decisions),
            candidate_counts_by_layer=tuple(
                sorted((layer, len(items)) for layer, items in by_layer.items())
            ),
            evaluated_counts_by_layer=tuple(sorted(evaluated_counts_by_layer.items())),
        )


__all__ = [
    "ConversationWindowRecallIndex",
    "MultiSourceRecallIndex",
    "RecallCandidateSelector",
    "derive_memory_age_tier",
]
