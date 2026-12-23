"""Whole content words for candidate nomination, never a continuity verdict."""
from collections import Counter
from functools import lru_cache
import math

from .state_changes import search_text


@lru_cache(maxsize=8192)
def content_terms(text, min_length=2):
    # jieba is already used by the query builder. Keep word boundaries here:
    # character overlap such as 她先/让她 is not an independent content anchor.
    import jieba.posseg as pseg
    return frozenset(word.casefold() for word, tag in pseg.cut(text)
                     if len(word) >= min_length and (tag.startswith(('n', 'v', 'a', 'i', 'l', 'z', 'j', 'b')) or tag == 'eng'))


def event_terms(event):
    return content_terms(search_text(event.summary, event.state_changes))


def common_content_terms(events):
    frequency = Counter(term for event in events for term in event_terms(event))
    cutoff = max(4, math.ceil(len(events) * .10))
    return frozenset(term for term, count in frequency.items() if count > cutoff)
