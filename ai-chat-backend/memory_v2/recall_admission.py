"""Evidence-based automatic admission, separate from ranking and tool search.

These are retrieval heuristics, not calibrated probabilities or event identity.
Recent dialogue nominates and ranks; admission requires the current query.
"""
import re
from .recall import _term_matches


def _topic_has_current_anchor(hit):
    """Weak semantic agreement also needs a topic term in the current match.

    A lone English function word is not enough to identify a topic. Named
    entities already have the stored-term/exact-match paths below.
    """
    terms = {term for term in hit.matched_terms
             if any(_term_matches(term, topic) for topic in hit.document.topics)}
    return any(re.search(r'[^a-z0-9_.-]', term, re.I) for term in terms) or len(terms) >= 2


def _has_meaningful_matched_term(hit) -> bool:
    terms = tuple(getattr(hit, 'matched_terms', ()) or ())
    return any(re.search(r'[^a-z0-9_.-]', term, re.I) for term in terms) or len(terms) >= 2


def recall_support_reason(hit):
    if getattr(hit, 'contextual_reason', '') == 'name_without_topic_support':
        return 'none', 'name_without_topic_support'
    if getattr(hit, 'contextual_reason', ''):
        return 'strong', hit.contextual_reason
    lexical_allowed = getattr(hit, 'lexical_support_allowed', True)
    # One shared title is not enough for a longer question about a particular
    # experience. The rest of the query must also overlap the source material.
    if (lexical_allowed and getattr(hit, 'keyword_score', 0.) >= 1.
            and hit.lexical_score >= .20):
        return 'strong', 'current_stored_term'
    if lexical_allowed and hit.direct_match:
        return 'strong', 'current_lexical'
    semantic = hit.semantic_score
    if semantic is not None and semantic >= .55:
        return 'strong', 'current_semantic'
    thematic = getattr(hit, 'topic_score', None)
    if (semantic is not None and semantic >= .50 and thematic is not None and thematic >= .42
            and _topic_has_current_anchor(hit)):
        return 'strong', 'summary_and_topic_semantic'
    if semantic is not None and getattr(getattr(hit, 'document', None), 'source_layer', '') == 'event':
        if (
            (semantic >= .535 and hit.lexical_score >= .05)
            or (semantic >= .52 and hit.lexical_score >= .08 and _has_meaningful_matched_term(hit))
            or (lexical_allowed and semantic >= .54)
        ):
            return 'secondary', 'semantic_secondary'
    # Optional embeddings can be unavailable; keep genuine lexical recovery.
    if lexical_allowed and semantic is None and hit.lexical_score >= .45:
        return 'strong', 'lexical_without_embeddings'
    return 'none', 'insufficient_query_support'


def recall_support_level(hit):
    return recall_support_reason(hit)[0]


def has_recall_support(hit):
    return recall_support_level(hit) != 'none'


