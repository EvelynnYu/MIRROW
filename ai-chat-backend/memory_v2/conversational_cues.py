"""Resolve a bare call or a recollected exchange from the speakers' own words."""
from collections import Counter
from dataclasses import dataclass, replace
import re
import unicodedata

from .dated_evidence import _owned_passages
from .recall import EventRecallIndex
from .source_time import instant
from .source_validation import nodes_and_proofs, validate_sources

_BARE = re.compile(r'[\w·]{1,24}')
_CALL_MARKS = ' \t\r\n！!？?。~～，,、'
_OCCASION = re.compile(r'(?:上|那|前)一?[次回](?P<scene>[^。！？!?；;…\n]{5,90})')
_GENERIC_ACTORS = frozenset(('他们', '她们', '它们', '别人', '人家'))
_CLOSING_MARKERS = ('先这样', '回头聊', '明天见', '拜拜', '晚安', '睡啦')
_COURTESY_PREFIX = re.compile(r'(?:好[吧啦的呀哦]?|行[吧啦]?|嗯+|那就?|先|早点(?:睡|休息)|你也|我也|我们)*')


@dataclass(frozen=True)
class Address:
    word: str
    repeated: bool


def _social_words(text):
    return ''.join(ch for ch in text if not ch.isspace() and not unicodedata.category(ch).startswith(('P', 'S')))


def closing_marker(text):
    """Return the actual social-ending anchor, if this turn is only a close."""
    clean = _social_words(text)
    return next((marker for marker in _CLOSING_MARKERS if clean.endswith(marker)
                 and _COURTESY_PREFIX.fullmatch(clean[:-len(marker)])), '')


def conversational_closing(text):
    """A short social close is not a request to reopen every old episode."""
    return bool(closing_marker(text))


def closing_memories(source, anchor, text, excluded, limit):
    """Offer a couple of short, genuinely similar closes without an event chain."""
    if anchor is None or not getattr(anchor, "timestamp", ""):
        return []
    from behavior_scheduler.bookshelf_search import sanitize_archive_text
    from .material_readers import Material
    marker = closing_marker(text)
    cutoff = instant(anchor.timestamp)
    seen_days = set()
    items = []
    with source._connect() as db:
        rows = db.execute(
            "SELECT message_id,content,active_date,timestamp FROM conversation_messages "
            "WHERE session_id=? AND active_date<? AND role='user' "
            "ORDER BY active_date DESC,timestamp DESC,id DESC LIMIT 240",
            (anchor.session_id, anchor.active_date))
        for mid, content, day, timestamp in rows:
            if mid in excluded or day in seen_days or instant(timestamp) >= cutoff:
                continue
            if closing_marker(content) != marker:
                continue
            text = sanitize_archive_text(content, limit=100)
            if not text:
                continue
            items.append(Material('original', mid, f'{day} 人类伙伴当时说「{text}」', (mid,)))
            seen_days.add(day)
            if len(items) >= min(limit, 2):
                break
    return items


def familiar_address(source, anchor, text, recent):
    """Identify a participant name or a word the speaker regularly addresses AI with."""
    from .recall_query import DIALOGUE_NAMES
    bare = text.strip(_CALL_MARKS).casefold()
    repeat = re.fullmatch(r'([\w·]{2,12}?)(?:[，,！!~～、\s]*\1)+', bare)
    word = repeat[1] if repeat else bare
    if not _BARE.fullmatch(word) or not word.isalnum():
        return None
    if recent and recent[-1].role == 'assistant':
        questions = re.findall(r'[^。！？!?\n]+[？?]', recent[-1].content.casefold())
        for question in questions:
            for fragment in re.split('[，,；;]', question):
                named = fragment.strip(_CALL_MARKS)
                if word in named and named != word:
                    return None
    cue = Address(word, bool(repeat))
    if word in {name.casefold() for name in DIALOGUE_NAMES.values()}:
        return cue
    if not 2 <= len(word) <= 5:
        return None
    if anchor is None or not getattr(anchor, "session_id", None):
        return None
    address = re.compile(r'^(?:' + re.escape(word) + r')+[，,！!~～。\s]+你', re.I)
    days = set()
    with source._connect() as db:
        for day, opening in db.execute(
                "SELECT active_date,substr(content,1,40) FROM conversation_messages "
                "WHERE session_id=? AND active_date<? AND role='user' AND content LIKE ?",
                (anchor.session_id, anchor.active_date, word + '%')):
            if address.match(opening):
                days.add(day)
                if len(days) >= 3:
                    return cue
    return None


def address_memories(source, anchor, cue, excluded, limit):
    """Use a prior call in the speaker's own words and what she actually went on to say."""
    if anchor is None or not getattr(anchor, "timestamp", ""):
        return []
    from behavior_scheduler.bookshelf_search import sanitize_archive_text
    from .material_readers import Material
    word = re.escape(cue.word)
    marks = '[' + re.escape(_CALL_MARKS) + ']*'
    opening = re.compile(r'^' + word + '(?:' + marks + word + ')+'
                         if cue.repeated else r'^' + word + r'(?=[，,！!~～。\s]|$)', re.I)
    # Keep one standalone call with its immediate sequel and one call with the
    # sequel in the same message. Both must be on different days.
    cases = {}
    cutoff = instant(anchor.timestamp)
    seen_days, seen_text = set(), set()
    with source._connect() as db:
        rows = db.execute(
            "SELECT message_id,content,active_date,timestamp FROM conversation_messages "
            "WHERE session_id=? AND active_date<? AND role='user' AND content LIKE ? "
            "ORDER BY active_date DESC,timestamp DESC,id DESC",
            (anchor.session_id, anchor.active_date, cue.word + '%'))
        for mid, raw, day, timestamp in rows:
            match = opening.match(raw)
            if not match or mid in excluded or day in seen_days:
                continue
            rest = raw[match.end():].strip(_CALL_MARKS)
            separate = not rest
            if separate in cases or instant(timestamp) >= cutoff:
                continue
            mids = (mid,)
            if separate:
                turns = source.read_message_neighborhood(mid, before=0, after=1, roles=('user',))
                if len(turns) != 2 or turns[0].message_id != mid:
                    continue
                next_turn = turns[1]
                gap = (instant(next_turn.timestamp) - instant(timestamp)).total_seconds()
                if (next_turn.message_id in excluded or next_turn.session_id != anchor.session_id
                        or next_turn.active_date != day or not 0 <= gap <= 15 * 60
                        or instant(next_turn.timestamp) >= cutoff):
                    continue
                rest = next_turn.content.strip()
                mids += (next_turn.message_id,)
            if len(rest.strip(_CALL_MARKS)) < 4 or opening.fullmatch(rest.strip(_CALL_MARKS)):
                continue
            detail = sanitize_archive_text(rest, limit=None)
            if not detail or detail in seen_text:
                continue
            quote = detail if separate else sanitize_archive_text(raw, limit=None)
            if len(quote) > 160:
                quote = quote[:159] + '…'
            if separate:
                call = sanitize_archive_text(raw, limit=40)
                body = f'{day} 人类伙伴喊「{call}」，接着她说「{quote}」'
            else:
                body = f'{day} 人类伙伴当时说「{quote}」'
            cases[separate] = Material('original', mid, body, mids)
            seen_days.add(day)
            seen_text.add(detail)
            if len(cases) >= min(limit, 2):
                break
    return list(cases.values())


def episode_clues(text):
    """Extract an actor and action plus an independent detail from one past clause."""
    match = _OCCASION.search(text)
    if not match:
        return None
    import jieba.posseg as pos
    clause = re.sub(r'[，,]\s*(?:你)?(?:还)?记得(?:吗|么|吧)?\s*$', '', match['scene']).removesuffix('的事')
    words = list(pos.cut(clause))
    for i, (actor, tag) in enumerate(words[:-1]):
        actor = actor.rstrip('就才又也都便')
        if len(actor) < 2 or actor in ('我们', '你们', '咱们') or not tag.startswith(('n', 'r', 'eng')):
            continue
        j = i + 1
        while j < len(words) and words[j].flag == 'd':
            j += 1
        if j == len(words):
            continue
        verb, tag = words[j]
        if not tag.startswith('v'):
            continue
        end = j + 1
        if end < len(words) and words[end].flag.startswith('u'):
            verb += words[end].word
            end += 1
        other = {w for w, t in words[:i] + words[end:] if len(w) >= 2 and t.startswith(('n', 'v', 'm', 'a', 'eng'))}
        if verb and other:
            return actor, verb, other
    return None


def locate_episode(service, query, clues, anchor):
    """Match an original and corroborate it in the same published box."""
    actor, action, detail = clues
    with service.source.chat._connect() as db:
        ids = {r[0] for r in db.execute(
            "SELECT message_id FROM conversation_messages WHERE session_id=? AND active_date<? "
            "AND role='user' AND instr(content,?)>0 AND instr(content,?)>0 LIMIT 33",
            (anchor.session_id, anchor.active_date, actor, action))}
    if not ids or len(ids) > 32:
        return ''
    all_boxes = [d for d in service.index.load_documents()
                 if d.source_layer == 'event' and len(d.event_ids) == 1]
    docs = [d for d in all_boxes if ids.intersection(d.source_message_ids)
            and EventRecallIndex._matches_filters(d, query)]
    if not docs or len(docs) > 32:
        return ''
    related = {mid for doc in docs for mid in doc.source_message_ids}
    ownership = Counter(mid for doc in all_boxes for mid in related.intersection(doc.source_message_ids))
    pattern = re.compile(re.escape(actor) + r'[就才又也都便]?' + re.escape(action))
    before = instant(anchor.timestamp)
    found = []
    for doc in docs:
        passages = _dialogue_passages(service, doc, ownership, before, anchor.session_id)
        if (any(r.message_id in ids and r.role == 'user' and pattern.search(s) for r, _, s in passages)
                and any(t in s for _, _, s in passages for t in detail)):
            found.append(doc)
    if len(found) != 1:
        return ''
    doc = found[0]
    _, proofs = nodes_and_proofs(service, doc)
    validate_sources(service, doc, proofs)
    return doc.document_id


def _dialogue_passages(service, doc, ownership, before, session):
    rows = {r.message_id: r for r in service.source.read_message_ids(doc.source_message_ids)
            if r.session_id == session and r.source_kind == 'chat' and instant(r.timestamp) < before}
    if doc.owned_source_parts is not None:
        return list(_owned_passages(doc, rows, before, session))
    bounded = [a for a in doc.source_anchors if a.span_start is not None]
    whole = set(doc.source_message_ids) - {a.message_id for a in bounded}
    passages = [(r, 0, r.content) for mid, r in rows.items() if mid in whole and ownership[mid] == 1]
    passages.extend(_owned_passages(replace(doc, owned_source_parts=bounded), rows, before, session))
    return passages


def related_scene_boxes(service, query, clues, anchor):
    """A retelling can use the summary's wording while its context lives in the actual exchange."""
    actor, action, other = clues
    empty = (), False
    if actor in _GENERIC_ACTORS:
        return empty
    verb = action.rstrip('了着过') or action
    boxes = [d for d in service.index.load_documents() if d.source_layer == 'event' and len(d.event_ids) == 1]
    candidates = [d for d in boxes if any(actor in s and verb in s for s in d.summaries)
                  and EventRecallIndex._matches_filters(d, query)]
    if not candidates or len(candidates) > 64:
        return empty
    related = {mid for d in candidates for mid in d.source_message_ids}
    ownership = Counter(mid for d in boxes for mid in related.intersection(d.source_message_ids))
    matches = []
    confirmed = False
    for d in candidates:
        passages = _dialogue_passages(service, d, ownership, instant(anchor.timestamp), anchor.session_id)
        details = {term for _, _, s in passages if actor in s for term in other if term in s}
        if details:
            matches.append(d)
            # Two words in separate parts of a long summary can describe unrelated acts.
            if any(actor in clause and any(term in clause for term in (verb, *details))
                   for text in d.summaries for clause in re.split(r'[，,。；;！？!?\n]', text)):
                confirmed = True
    # More than one occasion is still ambiguous. The regular event search handles it.
    if len(matches) > 3 or len({d.active_date_from for d in matches}) != 1:
        return empty
    for d in matches:
        _, proofs = nodes_and_proofs(service, d)
        validate_sources(service, d, proofs)
    # Keep companion boxes of this same day that also had the spoken detail.
    return tuple(d.document_id for d in matches), confirmed


_QUOTE_FRAGMENT_CUE_RE = re.compile(
    r"前半句|上半句|后半句|下半句|上一句|下一句|前面那句|后面那句|"
    r"接(?:什么|啥)|(?:前面|后面)(?:(?:接|说|写|是)了?)?(?:什么|啥|怎么说)|怎么说的|原话|原句|原文|逐字"
)
_QUOTE_CONTINUATION_CUE_RE = re.compile(
    r"前半句|上半句|后半句|下半句|上一句|下一句|前面那句|后面那句|接(?:什么|啥)|(?:前面|后面)(?:(?:接|说|写|是)了?)?(?:什么|啥|怎么说)"
)
_QUOTE_FRAGMENT_SHELL_RE = re.compile(
    r"^(?:请问|帮我查下?|我(?:当时|之前|上次)?说的?|你(?:当时|之前|上次)?说的?)"
)
_QUOTE_FRAGMENT_CLUE_SPLIT_RE = re.compile(
    r"^(?P<clue>.{2,32}?)(?:说(?:过)?的|提(?:过)?的|写的|问的|那句|这句)\s*(?P<frag>.{2,60})$"
)
_QUOTE_FRAGMENT_TAIL_RE = re.compile(
    r"[，,\s]*(?:(?:它的?|这句|那句)?(?:的)?(?:前半句|上半句|后半句|下半句|上一句|下一句|前面那句|后面那句|前面|后面|"
    r"原话|原句|原文))(?:(?:接|说|写|是)(?:了)?(?:什么|啥|怎么说(?:的)?|怎么写(?:的)?)?)?[来着吗呢呀啊？?\s]*$|"
    r"[，,\s]*(?:后面|前面)?(?:接|怎么说(?:的)?)(?:什么|啥)?[来着吗呢呀啊？?\s]*$"
)
_QUOTE_NORM_RE = re.compile(r"[\s，,。！？!?.、；;：:…~～「」『』“”\"'（）()《》]+")
_QUOTE_SPLIT_CLEAN_RE = re.compile(r"[\s，,。！？!?.、；;：:…~～「」『』“”\"'（）()《》]+")


def _extract_quote_fragment_and_clue(query_text: str) -> tuple[str, bool, str]:
    """Return fragment, whether it was explicitly quoted, and any extra disambiguating clue."""
    raw = str(query_text or "").strip()
    if not raw:
        return "", False, ""
    quoted = re.search(r"[「『“\"]([^」』”\"]{2,120})[」』”\"]", raw)
    if quoted:
        clue = (raw[: quoted.start()] + " " + raw[quoted.end() :]).strip()
        return quoted.group(1).strip(), True, clue
    if not _QUOTE_FRAGMENT_CUE_RE.search(raw):
        return "", False, ""
    body = _QUOTE_FRAGMENT_TAIL_RE.sub("", raw).strip(" \t\r\n，,。！？!?")
    clue_prefix = ""
    split_m = _QUOTE_FRAGMENT_CLUE_SPLIT_RE.match(body)
    if split_m:
        clue_prefix = split_m.group("clue").strip()
        body = split_m.group("frag").strip(" \t\r\n，,。！？!?")
    else:
        body = _QUOTE_FRAGMENT_SHELL_RE.sub("", body).strip(" \t\r\n，,。！？!?")
    if body.startswith("关于") or (re.search(r"关于|那句|这句", body) and "，" not in body and "," not in body and len(body) > 12):
        return "", False, ""
    return body, False, clue_prefix


def _extract_quote_fragment(query_text: str) -> tuple[str, bool]:
    """Return normalized-ready fragment and whether it was explicitly quoted."""
    frag, is_quoted, _ = _extract_quote_fragment_and_clue(query_text)
    return frag, is_quoted


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _quote_fts_candidate_message_ids(
    service,
    fragment: str,
    norm_frag: str,
    *,
    date_from: str = "",
    date_to: str = "",
    max_mids: int = 400,
) -> list[str]:
    """Use the shared FTS sidecar to shortlist candidate message IDs for verbatim lookup."""
    fts_sel = getattr(service, "lexical_selector", None)
    index = getattr(service, "index", None)
    if fts_sel is None or index is None or not hasattr(fts_sel, "search_document_keys"):
        return []
    raw_tokens: list[str] = []
    seen_tok: set[str] = set()
    for part in _QUOTE_SPLIT_CLEAN_RE.split(fragment):
        clean_part = part.strip().casefold()
        if not clean_part:
            continue
        if re.fullmatch(r"[a-z0-9_.-]+", clean_part):
            if clean_part not in seen_tok:
                seen_tok.add(clean_part)
                raw_tokens.append(clean_part)
        else:
            for i in range(len(clean_part) - 1):
                bg = clean_part[i : i + 2]
                if bg not in seen_tok:
                    seen_tok.add(bg)
                    raw_tokens.append(bg)
    if not raw_tokens and len(norm_frag) >= 2:
        for i in range(len(norm_frag) - 1):
            bg = norm_frag[i : i + 2]
            if bg not in seen_tok:
                seen_tok.add(bg)
                raw_tokens.append(bg)
    if not raw_tokens:
        return []
    docs = index.load_documents()
    if not docs:
        return []
    fts_sel.synchronize(docs)
    and_tokens = raw_tokens[:4]
    or_tokens = raw_tokens[:6]
    keys = fts_sel.search_document_keys(
        " AND ".join(f'"{t}"' for t in and_tokens),
        date_from=date_from,
        date_to=date_to,
        layers=("conversation", "event"),
        limit=240,
    )
    if not keys and len(or_tokens) > 1:
        keys = fts_sel.search_document_keys(
            " OR ".join(f'"{t}"' for t in or_tokens),
            date_from=date_from,
            date_to=date_to,
            layers=("conversation", "event"),
            limit=240,
        )
    if not keys:
        return []
    by_key = {f"{d.source_layer}\x1f{d.document_id}": d for d in docs}
    mids: list[str] = []
    seen_mids: set[str] = set()
    for key in keys:
        doc = by_key.get(key)
        if doc is None:
            continue
        for mid in doc.source_message_ids:
            if mid and mid not in seen_mids:
                seen_mids.add(mid)
                mids.append(mid)
                if len(mids) >= max_mids:
                    return mids
    return mids


def quote_fragment_memories(
    source,
    anchor,
    query_text: str,
    excluded,
    limit: int,
    *,
    before=None,
    date_from: str = "",
    date_to: str = "",
    service=None,
    recent=(),
):
    """Locate verified unedited original chat turns matching an explicit or short verbatim fragment."""
    from behavior_scheduler.bookshelf_search import sanitize_archive_text
    from .continuation_content import content_terms
    from .conversation_source import is_canonical_session_id
    from .material_readers import Material
    from .recall import _STOP_TERMS
    from .recall_ranking import _SHORT_GREETING_STOP

    if source is None or limit <= 0:
        return []
    fragment, is_quoted, clue_prefix = _extract_quote_fragment_and_clue(query_text)
    if not fragment:
        return []
    norm_frag = _QUOTE_NORM_RE.sub("", fragment).casefold()
    min_len = 2
    if len(norm_frag) < min_len:
        return []
    if not is_quoted and (norm_frag in _STOP_TERMS or norm_frag in _SHORT_GREETING_STOP):
        return []

    cutoff = before if before is not None else (instant(anchor.timestamp) if anchor is not None and getattr(anchor, "timestamp", "") else None)
    canonical_only = bool(getattr(source, "canonical_sessions_only", False))
    is_short_unquoted = (not is_quoted) and len(norm_frag) < 4
    collect_limit = 48 if is_short_unquoted else max(min(limit, 3), 8)
    matched_rows: list[tuple[str, str, str, str, str, str, float]] = []
    seen_mids: set[str] = set()

    def _accept_and_collect(mid: str, role: str, content: str, day: str, ts_str: str, sess_id: str) -> None:
        if canonical_only and not is_canonical_session_id(sess_id):
            return
        if mid in excluded or mid in seen_mids:
            return
        if date_from and day < date_from:
            return
        if date_to and day > date_to:
            return
        ts_epoch = 0.0
        if ts_str:
            try:
                ts_val = instant(ts_str)
                if cutoff is not None and ts_val >= cutoff:
                    return
                ts_epoch = ts_val.timestamp()
            except ValueError:
                pass
        clean = sanitize_archive_text(content, limit=max(400, len(content)))
        if not clean:
            return
        norm_content = _QUOTE_NORM_RE.sub("", clean).casefold()
        if norm_frag not in norm_content:
            return
        seen_mids.add(mid)
        matched_rows.append((mid, role, day, ts_str, sess_id, clean, ts_epoch))

    # 1. Fast FTS-first narrowing when service is available.
    if service is not None and hasattr(source, "read_message_ids"):
        cand_mids = _quote_fts_candidate_message_ids(
            service, fragment, norm_frag, date_from=date_from, date_to=date_to
        )
        if cand_mids:
            try:
                msgs = source.read_message_ids(tuple(dict.fromkeys(cand_mids)))
            except Exception:
                msgs = []
            for m in msgs:
                if (
                    getattr(m, "role", "") in ("user", "assistant")
                    and getattr(m, "source_kind", "chat") == "chat"
                    and not getattr(m, "event_type", "")
                ):
                    _accept_and_collect(
                        str(m.message_id),
                        str(m.role),
                        str(m.content),
                        str(m.active_date),
                        str(m.timestamp),
                        str(m.session_id),
                    )
            matched_rows.sort(key=lambda r: (r[2], r[3], r[0]), reverse=True)
            matched_rows = matched_rows[:collect_limit]

    # 2. Bounded authoritative SQLite fallback when FTS is absent or missed.
    if not matched_rows:
        clauses = [
            "role IN ('user', 'assistant')",
            "is_wander=0",
            "is_sentinel=0",
            "is_reminder=0",
            "(event_type IS NULL OR event_type='')",
            "trim(content)<>''",
        ]
        params: list[object] = []
        if date_from:
            clauses.append("active_date>=?")
            params.append(date_from)
        if date_to:
            clauses.append("active_date<=?")
            params.append(date_to)

        clean_parts = [p for p in _QUOTE_SPLIT_CLEAN_RE.split(fragment) if len(p) >= 2]
        anchor_sub = max(clean_parts, key=len, default="")
        if anchor_sub:
            if len(anchor_sub) <= 3:
                clauses.append("content LIKE ? ESCAPE '\\'")
                params.append(f"%{_escape_like(anchor_sub)}%")
            else:
                head_tok = anchor_sub[:2]
                tail_tok = anchor_sub[-2:]
                clauses.append("content LIKE ? ESCAPE '\\'")
                params.append(f"%{_escape_like(head_tok)}%")
                if tail_tok != head_tok:
                    clauses.append("content LIKE ? ESCAPE '\\'")
                    params.append(f"%{_escape_like(tail_tok)}%")

        sql = (
            "SELECT message_id,role,content,active_date,timestamp,session_id FROM conversation_messages "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY active_date DESC,timestamp DESC,id DESC LIMIT 4000"
        )
        with source._connect() as db:
            for row in db.execute(sql, tuple(params)):
                if isinstance(row, dict) or hasattr(row, "keys"):
                    mid = str(row["message_id"])
                    role = str(row["role"])
                    content = str(row["content"])
                    day = str(row["active_date"])
                    timestamp = str(row["timestamp"])
                    sess_id = str(row["session_id"])
                else:
                    mid, role, content, day, timestamp, sess_id = (str(x) for x in row[:6])
                _accept_and_collect(mid, role, content, day, timestamp, sess_id)
                if len(matched_rows) >= collect_limit:
                    break

    if not matched_rows:
        return []

    max_return = min(limit, 3)
    if is_short_unquoted and len(matched_rows) > 6:
        speaker_pref = ""
        if re.search(r"我(?:当时|之前|上次)?(?:说|写|问)|人类伙伴", query_text):
            speaker_pref = "user"
        elif re.search(r"你(?:当时|之前|上次)?(?:说|写|回)|^AI|AI(?:当时|之前|上次)?说", query_text):
            speaker_pref = "assistant"
        cue_noise = {
            "原话", "原句", "原文", "前半句", "上半句", "后半句", "下半句",
            "上一句", "下一句", "前面", "后面", "怎么", "什么", "来着", "那句", "这句",
            norm_frag,
        }
        non_frag_query = query_text.replace(fragment, " ")
        clue_sources = [clue_prefix, non_frag_query]
        for msg in list(recent or ())[-2:]:
            msg_txt = str(getattr(msg, "content", "") or "")
            if msg_txt and fragment not in msg_txt:
                clue_sources.append(msg_txt)
        clue_terms = {
            t
            for src_txt in clue_sources
            if src_txt
            for t in content_terms(src_txt)
            if t not in cue_noise and t not in _STOP_TERMS
        }
        has_date_scope = bool(date_from or date_to)
        if not clue_terms and not speaker_pref and not has_date_scope:
            return []

        scored: list[tuple[tuple[int, int, float], tuple[str, str, str, str, str, str, float]]] = []
        for entry in matched_rows:
            mid, role, _day, _ts_str, sess_id, clean, ts_epoch = entry
            haystack = clean.casefold()
            if clue_terms and hasattr(source, "read_message_neighborhood") and not any(t in haystack for t in clue_terms):
                try:
                    for nb in source.read_message_neighborhood(mid, before=1, after=1, roles=("user", "assistant")):
                        if nb.session_id == sess_id and nb.source_kind == "chat":
                            haystack += "\n" + str(nb.content or "").casefold()
                except Exception:
                    pass
            clue_hits = sum(1 for t in clue_terms if t in haystack)
            speaker_match = int(bool(speaker_pref and role == speaker_pref))
            scored.append(((clue_hits, speaker_match, ts_epoch), entry))

        scored.sort(key=lambda item: item[0], reverse=True)
        if clue_terms:
            clue_matched = [entry for score_key, entry in scored if score_key[0] > 0]
            if clue_matched:
                matched_rows = clue_matched[:max_return]
            elif speaker_pref:
                speaker_matched = [entry for _, entry in scored if entry[1] == speaker_pref]
                if not speaker_matched:
                    return []
                matched_rows = speaker_matched[:max_return]
            elif has_date_scope:
                matched_rows = [entry for _, entry in scored[:max_return]]
            else:
                return []
        else:
            if speaker_pref:
                speaker_matched = [entry for _, entry in scored if entry[1] == speaker_pref]
                if not speaker_matched:
                    return []
                matched_rows = speaker_matched[:max_return]
            else:
                matched_rows = [entry for _, entry in scored[:max_return]]
    else:
        matched_rows = matched_rows[:max_return]

    wants_cont = bool(_QUOTE_CONTINUATION_CUE_RE.search(query_text))
    look_back = bool(re.search(r"前半句|上半句|上一句|前面那句|前面(?:接|说|写|是)", query_text))
    items = []
    for mid, role, day, ts_str, sess_id, clean, _ts_epoch in matched_rows:
        who = "人类伙伴" if role == "user" else "AI"
        body = f"{day} {who}（#{mid}）：{clean}"
        mids: tuple[str, ...] = (mid,)
        if wants_cont and hasattr(source, "read_message_neighborhood"):
            norm_clean = _QUOTE_NORM_RE.sub("", clean).casefold()
            frag_pos = norm_clean.find(norm_frag)
            near_end = frag_pos >= 0 and (len(norm_clean) - (frag_pos + len(norm_frag))) <= 4
            near_start = frag_pos >= 0 and frag_pos <= 4
            if (look_back and near_start) or (not look_back and near_end):
                try:
                    turns = source.read_message_neighborhood(
                        mid,
                        before=1 if look_back else 0,
                        after=0 if look_back else 1,
                        roles=("user", "assistant"),
                    )
                    adj = None
                    if look_back and len(turns) == 2 and turns[1].message_id == mid:
                        adj = turns[0]
                    elif not look_back and len(turns) == 2 and turns[0].message_id == mid:
                        adj = turns[1]
                    if (
                        adj is not None
                        and adj.message_id not in excluded
                        and adj.session_id == sess_id
                        and getattr(adj, "source_kind", "chat") == "chat"
                        and not getattr(adj, "event_type", "")
                        and (not canonical_only or is_canonical_session_id(adj.session_id))
                    ):
                        gap_ok = True
                        if ts_str and getattr(adj, "timestamp", ""):
                            try:
                                adj_ts = instant(adj.timestamp)
                                if cutoff is not None and adj_ts >= cutoff:
                                    gap_ok = False
                                elif abs((adj_ts - instant(ts_str)).total_seconds()) > 15 * 60:
                                    gap_ok = False
                            except ValueError:
                                gap_ok = False
                        if gap_ok:
                            adj_clean = sanitize_archive_text(adj.content, limit=240)
                            if adj_clean:
                                adj_who = "人类伙伴" if adj.role == "user" else "AI"
                                if look_back:
                                    body = f"{adj.active_date} {adj_who}（#{adj.message_id}）：{adj_clean}\n{body}"
                                    mids = (mid, adj.message_id)
                                else:
                                    body = f"{body}\n{adj.active_date} {adj_who}（#{adj.message_id}）：{adj_clean}"
                                    mids = (mid, adj.message_id)
                except Exception:
                    pass
        items.append(Material("original", mid, body, mids))
    return items


def recalled_original(service, query, anchor, hits):
    """Compare rare words from a past question against prior spoken turns locally."""
    from behavior_scheduler.recall_original import _open_originals, _spoken_text
    from contextlib import closing
    from .continuation_content import content_terms
    from .material_readers import Material
    from .recall_admission import has_recall_support

    terms = sorted(content_terms(query.text), key=lambda t: (-len(t), t))[:6]
    if not terms:
        return None
    accepted = [h for h in hits if h.document.source_layer == 'event' and has_recall_support(h)]
    best = max((h.semantic_score or 0. for h in accepted), default=0.)
    if best >= .70:
        return None
    # Count terms on the speaker's own earlier turns. Common forms of address
    # drop out by frequency, without a hand-maintained list of nicknames.
    matches = {term: [] for term in terms}
    where = " OR ".join("instr(lower(content), ?) > 0" for _ in terms)
    with closing(_open_originals(service.source.db_path)) as db:
        for row in db.execute(
            "SELECT rowid,content,message_id,active_date FROM conversation_messages "
            "WHERE session_id=? AND role='user' AND active_date<? AND timestamp<? "
            f"AND ({where})", (anchor.session_id, anchor.active_date, anchor.timestamp, *terms)):
            if row['message_id'] in query.exclude_message_ids or row['active_date'] in query.exclude_active_dates:
                continue
            words = row['content'].casefold()
            for term, ids in matches.items():
                if len(ids) <= 12 and term in words:
                    ids.append(row[0])
        rare = {term: ids for term, ids in matches.items() if 0 < len(ids) <= 12}
        ids = Counter(i for values in rare.values() for i in values)
        if not ids:
            return None
        turns = []
        for i, _ in ids.most_common(16):
            row = db.execute("SELECT * FROM conversation_messages WHERE rowid=?", (i,)).fetchone()
            if instant(row['timestamp']) >= instant(anchor.timestamp):
                continue
            text = _spoken_text(row)
            if text and len(text) <= 500 and any(t in text.casefold() for t in rare):
                turns.append((row, text))
    if not turns:
        return None
    scores = service.semantic_index.score_dialogue(query.text, [s for _, s in turns])
    winner = max(range(len(turns)), key=scores.__getitem__)
    row, text = turns[winner]
    mid = row['message_id']
    if scores[winner] < max(.60, best + .025) or any(mid in h.document.source_message_ids for h in accepted):
        return None
    shared = tuple(t for t in rare if t in text.casefold())
    return Material('original', mid, f"{row['active_date']} 人类伙伴（原话）\n{text}", (mid,)), shared
