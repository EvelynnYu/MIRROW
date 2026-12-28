"""Independent multi-question and multi-topic passage retrieval sharing one budget."""
from __future__ import annotations

from dataclasses import dataclass, is_dataclass, replace
import re
from types import SimpleNamespace
from typing import Sequence

from .continuation_content import content_terms
from .material_readers import Material
from .material_routing import asks_about_detail
from .recall import RecallHit, RecallResult
from .recall_context import RecallContextPolicy, build_recall_context
from .recall_evidence import RecallEvidenceBundle, RecallEvidenceGroup
from .recall_query import build_recall_query_envelope
from .recall_routing import route_recall_query
from .recall_service import ShadowRecallExecution

_QUOTED_SPAN_RE = re.compile(r"“[^”]*”|「[^」]*」|《[^》]*》|\"[^\"]*\"")
_TERM_SEP_RE = re.compile(r"[？?！!；;\n]+")
_COMMA_SEP_RE = re.compile(r"[，,]+")
_SPACE_SEP_RE = re.compile(r"[ \t]+")
_SPACE_Q_CUE_RE = re.compile(
    r"什么|啥(?:配色|颜色|型号|名字|牌子|价格|时候|地方|情况)?|哪[里儿个边位款些天]?|谁|多少|几[个次回天岁]?|怎么|态度|"
    r"(?P<ana>(?![得不了])[\u4e00-\u9fff])不(?P=ana)[呀啊呢]?$|吗[呀啊呢]?$"
)
_UNPUNCT_Q_BOUNDARY_RE = re.compile(
    r"(?:多少钱|啥(?:配色|颜色|型号|牌子|名字|价格|时候|地方|情况)|"
    r"在哪里|哪儿|在哪|是谁|(?<!为)什么(?!(?:颜色|配色|样子|意思|时候|地方|东西|牌子|型号|鬼|事))|几[个块元天次回岁]|"
    r"(?P<ana>(?![得不了])[\u4e00-\u9fff])不(?P=ana)|吗)"
    r"[呀啊呢吧来着]*(?=[A-Za-z0-9\u4e00-\u9fff]{4,})"
)
_FUTURE_ASIDE_RE = re.compile(
    r"^\s*(?:我们|咱俩|咱们|你|我|大家|一起){0,2}\s*\d{0,4}[年./-]?\d{0,2}[月./-]?\d{0,2}[日号]?\s*"
    r"(?:我们|咱俩|咱们|你|我|大家|一起){0,2}\s*(?:再去|再买|再做|再看|要去|准备|打算|计划|约好)"
)
_CONTINUATION_START_RE = re.compile(
    r"^(?:它|他|她|这|那|其|后来|然后|并且|而且|但是|不过|所以|结果|最后|顺便说|顺带|又)"
)
_TRANSITION_START_RE = re.compile(r"^(?:另外|还有|对了|顺便|以及|说到)")
_CAUSAL_TAIL_RE = re.compile(r"^(?:怪不得|难怪|所以|因此|原来如此)")
_CHOICE_ELAB_RE = re.compile(r"(?:还是|或者)")
_DATE_OR_TIME_EXPR_RE = re.compile(r"\d{4}年|\d{1,2}月\d{1,2}[日号]?|\d{1,2}[日号]|昨天|前天|去年|前年|上周|上个月")
_DATE_MONTH_RE = re.compile(r"(?:(?P<year>\d{4})年)?(?P<month>1[0-2]|0?[1-9])月\d{1,2}[日号]?")
_BARE_DAY_START_RE = re.compile(r"^(?P<prefix>[^0-9月]*?)(?P<day>(?<![0-9月])\d{1,2}[日号])")


@dataclass(frozen=True)
class QueryView:
    text: str
    kind: str  # "full", "sub_question", "passage_window"
    index: int


def _projection_materials(proj) -> list[Material]:
    texts_by_key: dict[tuple[str, str], list[str]] = {}
    for layer, key, body in getattr(proj, "routed_material_texts", ()):
        if body:
            texts_by_key.setdefault((layer, key), []).append(body)
    items: list[Material] = []
    for layer, key, mids, eids in getattr(proj, "routed_materials", ()):
        bodies = texts_by_key.get((layer, key))
        if not bodies:
            continue
        body = bodies.pop(0)
        if not body:
            continue
        items.append(
            Material(
                layer=layer,
                key=key,
                text=body,
                message_ids=mids,
                event_ids=eids,
            )
        )
    return items


def _substantive_len(text: str) -> int:
    return len(re.sub(r"[\s\W_]+", "", str(text or "")))


def _split_outside_quotes(text: str, sep_pattern: re.Pattern[str], *, keep_delim: bool = False) -> list[str]:
    clean = str(text or "")
    if not clean:
        return []
    masked_chars = list(clean)
    for m in _QUOTED_SPAN_RE.finditer(clean):
        for idx in range(m.start(), m.end()):
            masked_chars[idx] = "X"
    masked = "".join(masked_chars)

    parts: list[str] = []
    pos = 0
    for sep in sep_pattern.finditer(masked):
        end = sep.end() if keep_delim else sep.start()
        piece = clean[pos:end].strip()
        if piece:
            parts.append(piece)
        pos = sep.end()
    tail = clean[pos:].strip()
    if tail:
        parts.append(tail)
    return parts


def _inherit_question_months(questions: list[str]) -> tuple[str, ...]:
    if len(questions) < 2:
        return tuple(questions)
    resolved: list[str] = []
    prev_year = ""
    prev_month = ""
    for item in questions:
        current = item
        has_month = bool(_DATE_MONTH_RE.search(current))
        if not has_month and prev_month:
            bare = _BARE_DAY_START_RE.match(current)
            if bare:
                month_prefix = f"{prev_year}年{prev_month}月" if prev_year else f"{prev_month}月"
                day_start = bare.start("day")
                current = current[:day_start] + month_prefix + current[day_start:]
                has_month = True
        resolved.append(current)
        if has_month:
            m = _DATE_MONTH_RE.search(current)
            if m:
                prev_year = m.group("year") or ""
                prev_month = m.group("month")
    return tuple(resolved)


def split_independent_questions(text: str) -> tuple[str, ...]:
    """Split a turn into 2-3 self-contained independent questions, or return empty."""
    clean = str(text or "").strip()
    if not clean or len(clean) < 8:
        return ()

    # Keep quoted spans intact when splitting on sentence terminators.
    raw_segments = _split_outside_quotes(clean, _TERM_SEP_RE, keep_delim=True)
    segments = [seg for seg in raw_segments if _substantive_len(seg) >= 4]
    question_segments = [
        seg for seg in segments
        if ("?" in seg or "？" in seg or asks_about_detail(seg))
        and not _FUTURE_ASIDE_RE.search(seg)
    ]
    if len(question_segments) >= 2:
        if any(_CONTINUATION_START_RE.match(seg) for seg in question_segments[1:]):
            # Shared-subject continuation questions remain unified unless >1 explicit '?'
            if not all("?" in seg or "？" in seg for seg in question_segments):
                return ()
        resolved = _inherit_question_months(question_segments[:8])
        if len(resolved) == 2:
            q0, q1 = resolved
            d0 = _DATE_OR_TIME_EXPR_RE.findall(q0)
            d1 = _DATE_OR_TIME_EXPR_RE.findall(q1)
            shared_terms = (content_terms(q0) & content_terms(q1)) - {"什么", "啥", "哪些", "多少", "几个", "几次", "哪里", "怎么", "最后", "我们"}
            if not (d0 and d1 and d0 != d1) and shared_terms and (_CHOICE_ELAB_RE.search(q1) or len(q1) <= 18):
                return ()
        return resolved

    if len(segments) <= 1:
        comma_parts = [p for p in _split_outside_quotes(clean, _COMMA_SEP_RE) if _substantive_len(p) >= 4]
        if 2 <= len(comma_parts) <= 6:
            if (
                all(asks_about_detail(p) for p in comma_parts)
                and not any(_FUTURE_ASIDE_RE.search(p) for p in comma_parts)
                and not any(_CONTINUATION_START_RE.match(p) for p in comma_parts[1:])
            ):
                return _inherit_question_months(comma_parts)
        space_parts = [p for p in _split_outside_quotes(clean, _SPACE_SEP_RE) if _substantive_len(p) >= 4]
        if 2 <= len(space_parts) <= 8:
            if (
                all(asks_about_detail(p) or _SPACE_Q_CUE_RE.search(p) for p in space_parts)
                and not any(_FUTURE_ASIDE_RE.search(p) for p in space_parts)
                and not any(_CONTINUATION_START_RE.match(p) for p in space_parts[1:])
            ):
                return _inherit_question_months(space_parts)
        if len(space_parts) <= 1 and len(comma_parts) <= 1:
            spaceless_parts: list[str] = []
            pos = 0
            for boundary in _UNPUNCT_Q_BOUNDARY_RE.finditer(clean):
                piece = clean[pos : boundary.end()].strip()
                if piece:
                    spaceless_parts.append(piece)
                pos = boundary.end()
            tail_piece = clean[pos:].strip()
            if tail_piece:
                spaceless_parts.append(tail_piece)
            if (
                2 <= len(spaceless_parts) <= 8
                and all(_substantive_len(p) >= 4 for p in spaceless_parts)
                and all(_SPACE_Q_CUE_RE.search(p.rstrip("？?")) for p in spaceless_parts)
                and not any(_FUTURE_ASIDE_RE.search(p) for p in spaceless_parts)
                and not any(_CONTINUATION_START_RE.match(p) for p in spaceless_parts[1:])
            ):
                return _inherit_question_months(spaceless_parts)
    return ()


def _char_overlap_windows(piece: str, *, target_chars: int = 100, overlap: int = 25) -> list[str]:
    clean = str(piece or "").strip()
    if len(clean) <= target_chars:
        return [clean] if clean else []
    step = max(35, target_chars - overlap)
    out: list[str] = []
    pos = 0
    total = len(clean)
    while pos < total:
        end = min(total, pos + target_chars)
        slice_text = clean[pos:end].strip()
        if slice_text and slice_text not in out:
            out.append(slice_text)
        if end >= total:
            break
        pos += step
    return out


def _group_units(units: Sequence[str], *, target_chars: int, overlap_units: int = 1) -> list[str]:
    windows: list[str] = []
    i = 0
    n = len(units)
    while i < n:
        cur = units[i]
        j = i + 1
        while j < n:
            if _TRANSITION_START_RE.match(units[j]):
                break
            # Keep distinct sentence topics from being diluted by unrelated filler.
            if len(cur) >= 12 and cur[-1] in "。！？；;\n" and not (content_terms(cur) & content_terms(units[j])):
                break
            candidate = cur + units[j]
            if len(candidate) > target_chars:
                break
            cur = candidate
            j += 1
        if cur and cur not in windows:
            windows.append(cur)
        if j >= n:
            break
        # Do not overlap across explicit topic transitions or unrelated sentences.
        if (
            (j - i) >= 2
            and not _TRANSITION_START_RE.match(units[j])
            and not (cur[-1:] in "。！？；;\n" and not (content_terms(cur) & content_terms(units[j])))
        ):
            i = j - min(overlap_units, j - i - 1)
        else:
            i = j
    return list(dict.fromkeys(windows))


def _compute_char_coverage(selected: Sequence[str], source_text: str) -> float:
    total_len = len(source_text)
    if total_len <= 0 or not selected:
        return 0.0 if selected else 1.0
    intervals: list[tuple[int, int]] = []
    cursor = 0
    for win in selected:
        if not win:
            continue
        pos = source_text.find(win, cursor)
        if pos < 0:
            pos = source_text.find(win)
        if pos >= 0:
            intervals.append((pos, pos + len(win)))
            cursor = max(cursor, pos + 1)
    if not intervals:
        covered = sum(len(w) for w in selected)
        return min(1.0, covered / total_len)
    intervals.sort()
    merged: list[list[int]] = [[intervals[0][0], intervals[0][1]]]
    for start, end in intervals[1:]:
        if start <= merged[-1][1]:
            if end > merged[-1][1]:
                merged[-1][1] = end
        else:
            merged.append([start, end])
    covered_chars = sum(end - start for start, end in merged)
    return min(1.0, round(covered_chars / total_len, 4))


def _balanced_select(windows: Sequence[str], max_windows: int, *, source_text: str = "") -> tuple[tuple[str, ...], float]:
    total = len(windows)
    if total <= max_windows:
        cov = 1.0
        if source_text:
            cov = _compute_char_coverage(windows, source_text)
        return tuple(windows), cov
    if max_windows <= 2:
        selected = tuple(windows[i] for i in dict.fromkeys((0, total - 1))[:max_windows])
        return selected, (_compute_char_coverage(selected, source_text) if source_text else len(selected) / total)

    term_sets = [content_terms(w) for w in windows]
    df: dict[str, int] = {}
    for tset in term_sets:
        for t in tset:
            df[t] = df.get(t, 0) + 1
    rarity_scores = [sum(1.0 / df[t] for t in tset) for tset in term_sets]

    interior_count = max_windows - 2
    interior_start, interior_end = 1, total - 1
    span = interior_end - interior_start
    chosen_idxs: list[int] = [0]
    for b in range(interior_count):
        b_start = interior_start + (b * span) // interior_count
        b_end = interior_start + ((b + 1) * span) // interior_count
        if b_end <= b_start:
            b_end = min(interior_end, b_start + 1)
        b_mid = (b_start + b_end - 1) / 2.0
        candidates = [idx for idx in range(b_start, b_end) if idx > chosen_idxs[-1]]
        if candidates:
            best_idx = max(
                candidates,
                key=lambda idx: (round(rarity_scores[idx], 4), -abs(idx - b_mid)),
            )
            chosen_idxs.append(best_idx)
    if total - 1 > chosen_idxs[-1]:
        chosen_idxs.append(total - 1)
    selected = tuple(windows[i] for i in chosen_idxs)
    cov = _compute_char_coverage(selected, source_text) if source_text else len(selected) / total
    return selected, cov


def split_user_query_passages(
    text: str,
    *,
    target_chars: int = 110,
    min_split_chars: int = 110,
    max_windows: int = 8,
) -> tuple[tuple[str, ...], float]:
    """Three-tier passage windowing isolated strictly to recall query orchestration."""
    clean = str(text or "").strip()
    if not clean:
        return (), 1.0

    # Tier 1: Sentence split outside quotes
    sentences = _split_outside_quotes(clean, re.compile(r"(?<=[。！？；;\n])"), keep_delim=True)
    # Tier 2: Sub-split any long sentence on commas
    units: list[str] = []
    for sent in sentences or [clean]:
        if len(sent) > target_chars:
            sub = _split_outside_quotes(sent, re.compile(r"(?<=[，,])"), keep_delim=True)
            pieces = sub if len(sub) > 1 else [sent]
        else:
            pieces = [sent]
        # Tier 3: Unpunctuated pieces longer than target_chars get overlapping char slices
        for piece in pieces:
            if len(piece) > target_chars:
                units.extend(_char_overlap_windows(piece, target_chars=min(100, target_chars), overlap=25))
            elif piece.strip():
                units.append(piece.strip())

    if len(clean) <= min_split_chars:
        clauses = _split_outside_quotes(clean, re.compile(r"(?<=[，,。！？；;\n])"), keep_delim=True)
        substantive = [
            c for c in clauses
            if _substantive_len(c) >= 6 and not _CAUSAL_TAIL_RE.match(c)
        ]
        if len(substantive) < 3:
            return (), 1.0
        term_sets = [content_terms(c) for c in substantive]
        has_transition = any(_TRANSITION_START_RE.match(c) for c in clauses[1:])
        disjoint_pairs = sum(
            1 for a, b in zip(term_sets, term_sets[1:]) if not (a & b)
        )
        if not ((has_transition and disjoint_pairs >= 1) or (len(substantive) >= 4 and disjoint_pairs >= 2)):
            return (), 1.0
        short_target = min(42, max(24, len(clean) // 2))
        windows = _group_units(clauses, target_chars=short_target, overlap_units=1)
        if len(windows) < 2:
            return (), 1.0
        return _balanced_select(windows, max_windows, source_text=clean)

    if len(units) < 2:
        return (), 1.0
    windows = _group_units(units, target_chars=target_chars, overlap_units=1)
    if len(windows) < 2:
        return (), 1.0
    return _balanced_select(windows, max_windows, source_text=clean)


def build_recall_query_views(
    text: str,
    *,
    has_second_event: bool = False,
) -> tuple[tuple[QueryView, ...], float]:
    """Return multiple search views only when the turn holds distinct questions or topics."""
    if has_second_event:
        return (), 1.0
    questions = split_independent_questions(text)
    if len(questions) >= 2:
        return tuple(QueryView(q, "sub_question", i) for i, q in enumerate(questions)), 1.0
    passages, coverage = split_user_query_passages(text)
    if len(passages) >= 2:
        if len(str(text or "").strip()) > 360:
            return tuple(QueryView(piece, "passage_window", i) for i, piece in enumerate(passages)), coverage
        views = (
            QueryView(text, "full", 0),
            *(QueryView(piece, "passage_window", i + 1) for i, piece in enumerate(passages)),
        )
        return views, coverage
    return (), 1.0


def run_multi_view_automatic_projection(
    service,
    query,
    envelope,
    reference_date,
    anchor,
    limit: int,
    policy: RecallContextPolicy | None,
    force_detail: bool | None,
    recent,
    *,
    views: tuple[QueryView, ...],
    coverage_ratio: float = 1.0,
    relax_required_hours: bool = False,
) -> tuple[ShadowRecallExecution, RecallContextProjection]:
    """Execute independent query views and merge under one shared cap and rerank pass."""
    from .material_recall import _merge, automatic_projection

    full_policy = policy or RecallContextPolicy()
    view_cap = min(int(limit), full_policy.max_hits)
    per_view_limit = min(int(limit), max(3, (view_cap + len(views) - 1) // len(views) + 1))

    per_view_hits: list[list[tuple[RecallHit, RecallEvidenceGroup | None]]] = []
    per_view_materials: list[list[Material]] = []
    view_executions: list[tuple[QueryView, ShadowRecallExecution]] = []

    for view in views:
        if view.kind == "sub_question":
            v_envelope = (
                envelope
                if view.text == query.text
                else build_recall_query_envelope(view.text, recent, reference_date=reference_date)
            )
            v_query = replace(
                query,
                text=view.text,
                variants=(),
                context_text=v_envelope.context_text,
                support_text=v_envelope.support_text,
                reply_reference=bool(full_policy.private_dialogue and v_envelope.reply_to_question),
                comparison_text="",
                speaker_comparison_text="",
            )
        elif view.kind == "full":
            v_envelope = envelope
            v_query = query
        else:
            # Passage window inside user's own current turn: keep full-turn exclusions
            # and cutoff bounds, without letting AI's old turns override this window.
            if is_dataclass(envelope):
                v_envelope = replace(envelope, variants=(), reply_to_question=False)
            elif envelope is not None:
                v_envelope = SimpleNamespace(
                    **{**vars(envelope), "variants": (), "reply_to_question": False}
                )
            else:
                v_envelope = None
            v_query = replace(
                query,
                text=view.text,
                variants=(),
                support_text=view.text,
                reply_reference=False,
                comparison_text="",
                speaker_comparison_text="",
            )

        v_exec, v_proj = automatic_projection(
            service,
            v_query,
            v_envelope,
            reference_date,
            anchor,
            per_view_limit,
            full_policy,
            force_detail,
            recent,
            relax_required_hours=relax_required_hours,
            _allow_multi_split=False,
            _allow_present_passage_recall=(view.kind == "passage_window"),
        )
        view_executions.append((view, v_exec))

        rendered_docs = set(v_proj.rendered_documents)
        group_by_rank = {g.rank: g for g in v_exec.evidence.groups}
        hits_with_evidence: list[tuple[RecallHit, RecallEvidenceGroup | None]] = []
        for idx, hit in enumerate(v_exec.result.hits, start=1):
            identity = (hit.document.source_layer, hit.document.document_id)
            if identity in rendered_docs:
                hits_with_evidence.append((hit, group_by_rank.get(idx)))
        per_view_hits.append(hits_with_evidence)

        per_view_materials.append(_projection_materials(v_proj))

    # Round-robin seat allocation across active views: strong/secondary hits claim
    # seats first; bounded weak_evidence_fallback hits supplement uncovered views.
    merged_hits: list[RecallHit] = []
    merged_groups: list[RecallEvidenceGroup] = []
    seen_doc_ids: set[tuple[str, str]] = set()
    seen_event_ids: set[str] = set()

    strong_views = [
        [(h, g) for h, g in items if getattr(h, "contextual_reason", "") != "weak_evidence_fallback"]
        for items in per_view_hits
    ]
    weak_views = [
        [(h, g) for h, g in items if getattr(h, "contextual_reason", "") == "weak_evidence_fallback"]
        for items in per_view_hits
    ]

    max_depth = max((len(items) for items in strong_views), default=0)
    for depth in range(max_depth):
        for view_items in strong_views:
            if len(merged_hits) >= view_cap:
                break
            if depth >= len(view_items):
                continue
            hit, ev_group = view_items[depth]
            doc = hit.document
            identity = (doc.source_layer, doc.document_id)
            if identity in seen_doc_ids:
                continue
            if doc.event_ids and set(doc.event_ids).issubset(seen_event_ids):
                continue
            seen_doc_ids.add(identity)
            seen_event_ids.update(doc.event_ids)
            merged_hits.append(hit)
            if ev_group is not None:
                merged_groups.append(replace(ev_group, rank=len(merged_hits)))

    weak_added = 0
    for pass_partially_covered in (False, True):
        for view_idx, weak_items in enumerate(weak_views):
            if len(merged_hits) >= view_cap or weak_added >= 2:
                break
            if bool(strong_views[view_idx]) != pass_partially_covered or not weak_items:
                continue
            for hit, ev_group in weak_items:
                if len(merged_hits) >= view_cap or weak_added >= 2:
                    break
                doc = hit.document
                identity = (doc.source_layer, doc.document_id)
                if identity in seen_doc_ids:
                    continue
                if doc.event_ids and set(doc.event_ids).issubset(seen_event_ids):
                    continue
                seen_doc_ids.add(identity)
                seen_event_ids.update(doc.event_ids)
                merged_hits.append(hit)
                weak_added += 1
                if ev_group is not None:
                    merged_groups.append(replace(ev_group, rank=len(merged_hits)))
                break

    # Fallback once to full single query if independent sub-questions all missed,
    # or supplement unseen hits/materials if any sub-question missed completely.
    any_sub_missed = any(not h and not m for h, m in zip(per_view_hits, per_view_materials))
    if (
        views
        and all(v.kind == "sub_question" for v in views)
        and (not merged_hits and not any(per_view_materials) or (any_sub_missed and len(merged_hits) < view_cap))
    ):
        fb_exec, fb_proj = automatic_projection(
            service,
            query,
            envelope,
            reference_date,
            anchor,
            per_view_limit if merged_hits or any(per_view_materials) else limit,
            policy,
            force_detail,
            recent,
            relax_required_hours=relax_required_hours,
            _allow_multi_split=False,
        )
        if not merged_hits and not any(per_view_materials):
            return fb_exec, fb_proj
        view_executions.append((QueryView(query.text, "full_fallback", len(views)), fb_exec))
        fb_rendered = set(fb_proj.rendered_documents)
        fb_groups = {g.rank: g for g in fb_exec.evidence.groups}
        for idx, hit in enumerate(fb_exec.result.hits, start=1):
            if len(merged_hits) >= view_cap:
                break
            doc = hit.document
            identity = (doc.source_layer, doc.document_id)
            if identity in fb_rendered and identity not in seen_doc_ids:
                if doc.event_ids and set(doc.event_ids).issubset(seen_event_ids):
                    continue
                seen_doc_ids.add(identity)
                seen_event_ids.update(doc.event_ids)
                merged_hits.append(hit)
                ev_group = fb_groups.get(idx)
                if ev_group is not None:
                    merged_groups.append(replace(ev_group, rank=len(merged_hits)))
        fb_mats = _projection_materials(fb_proj)
        if fb_mats:
            per_view_materials.append(fb_mats)

    used_mids: set[str] = {
        mid
        for h in merged_hits
        for mid in h.document.source_message_ids
    } | {
        m.message_id
        for g in merged_groups
        for m in g.messages
    }
    merged_materials: list[Material] = []
    seen_mat_keys: set[tuple[str, str]] = set()
    independent_mat_count = 0
    max_mat_depth = max((len(items) for items in per_view_materials), default=0)
    for depth in range(max_mat_depth):
        for mat_items in per_view_materials:
            if depth >= len(mat_items):
                continue
            item = mat_items[depth]
            m_key = (item.layer, item.key)
            if m_key in seen_mat_keys:
                continue
            if item.layer != "episode_node" and item.event_ids and seen_event_ids.intersection(item.event_ids):
                if item.layer != "original":
                    continue
            is_companion = (
                item.layer == "original"
                and (
                    bool(item.event_ids and seen_event_ids.intersection(item.event_ids))
                    or bool(item.message_ids and used_mids.intersection(item.message_ids))
                )
            )
            if not is_companion and (len(merged_hits) + independent_mat_count) >= view_cap:
                continue
            seen_mat_keys.add(m_key)
            if item.layer != "episode_node":
                seen_event_ids.update(item.event_ids)
            used_mids.update(item.message_ids)
            if not is_companion:
                independent_mat_count += 1
            merged_materials.append(item)

    merged_evidence = RecallEvidenceBundle(
        expanded=bool(merged_groups),
        reason="multi_view_merged" if merged_groups else "not_expanded",
        groups=tuple(merged_groups),
        raw_content_chars=sum(len(m.content) for g in merged_groups for m in g.messages),
        truncated=any(ex.evidence.truncated for _, ex in view_executions),
        hard_char_limit=max((ex.evidence.hard_char_limit for _, ex in view_executions), default=1_800),
    )

    total_candidates = sum(ex.result.candidate_count for _, ex in view_executions)
    evaluated_vals = [ex.result.evaluated_count for _, ex in view_executions if ex.result.evaluated_count is not None]
    total_evaluated = sum(evaluated_vals) if evaluated_vals else None
    semantic_available = any(ex.result.semantic_available for _, ex in view_executions)
    merged_result = RecallResult(
        hits=tuple(merged_hits),
        candidate_count=total_candidates,
        semantic_available=semantic_available,
        semantic_status="ok" if semantic_available else "disabled",
        evaluated_count=total_evaluated,
    )

    merged_lanes = tuple(
        dict.fromkeys(
            lane
            for _, ex in view_executions
            for lane in ex.material_lanes
        )
    ) or ("event",)
    base_routing = (
        view_executions[0][1].routing
        if view_executions
        else route_recall_query(query.text, reference_date=reference_date)
    )
    merged_exec = ShadowRecallExecution(
        query=query,
        routing=base_routing,
        result=merged_result,
        evidence=merged_evidence,
        query_envelope=envelope,
        material_lanes=merged_lanes,
    )
    projection = build_recall_context(merged_result, merged_evidence, policy=full_policy)
    projection = replace(projection, hard_char_limit=full_policy.max_total_chars)
    return merged_exec, _merge(projection, merged_materials, max_hits=view_cap)
