"""Written occurrence numbers name an episode; they do not establish a frequency."""
from collections import defaultdict
import re

from .recurrence import family_key


_NUMBERED = re.compile(r'第\s*([0-9０-９]{1,9}|[一二两三四五六七八九十]{1,3})\s*次')
_CANONICAL = re.compile(r'第[0-9]+次')
_DIGITS = '零一二三四五六七八九'
_CHINESE = {word: str(n) for n, word in enumerate(_DIGITS)}
for _n in range(10, 100):
    _tens, _ones = divmod(_n, 10)
    _word = ('' if _tens == 1 else _DIGITS[_tens]) + '十' + (_DIGITS[_ones] if _ones else '')
    _CHINESE[_word] = str(_n)


def normalize_occurrences(text):
    if '第' not in text or '次' not in text:
        return text

    def normalize(match):
        number = match[1]
        value = str(int(number)) if number.isdecimal() else _CHINESE.get(number.replace('两', '二'))
        return f'第{value}次' if value is not None else match[0]
    return _NUMBERED.sub(normalize, text)


def occurrence_terms(text):
    return _CANONICAL.findall(normalize_occurrences(text))


def conflicting_occurrences(query, hits):
    """Disambiguate siblings that describe the same numbered activity.

    A number on an unrelated activity, or a later summary that also recalls
    the requested occurrence, is not a competing version of that episode.
    """
    normalized_query = normalize_occurrences(query)
    wanted = set(_CANONICAL.findall(normalized_query))
    if len(wanted) != 1:
        return set()
    from .recall import _query_terms, _term_matches
    clues = _query_terms(_CANONICAL.sub(' ', normalized_query))
    if not clues:
        return set()
    groups = defaultdict(list)
    for hit in hits:
        doc = hit.document
        if doc.source_layer != 'event' or len(doc.event_ids) != 1 or len(doc.summaries) != 1:
            continue
        summary = normalize_occurrences(doc.summaries[0])
        marks = list(_CANONICAL.finditer(summary))
        if len(marks) != 1:
            continue
        number = marks[0][0]
        masked = summary.replace(number, '第#次')
        family = family_key(doc)
        clause = next(part.strip() for part in re.split(r'[，,。！!？?；;\n]', masked) if '第#次' in part)
        if family and any(_term_matches(t, clause.replace('第#次', ' ')) for t in clues):
            key = (family, clause)
        else:
            key = (doc.subject_ids, doc.participant_ids, doc.source_scope_ids, masked)
        groups[key].append((doc.document_id, number))
    conflicting = set()
    for members in groups.values():
        if len({number for _, number in members}) > 1:
            conflicting.update(doc_id for doc_id, number in members if number not in wanted)
    return conflicting
