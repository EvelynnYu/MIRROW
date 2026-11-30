"""Locate a remembered statement through the turn it shared with another topic."""
from dataclasses import replace
import re
from zoneinfo import ZoneInfo

from .material_routing import dated_comparison
from .recall import EventRecallIndex, _character_grams
from .source_time import instant
from .source_validation import nodes_and_proofs, validate_sources


def _owned_message_ids(doc):
    if doc.owned_source_parts is None:
        return set(doc.source_message_ids)
    return {p.message_id for p in doc.owned_source_parts}


def reported_parts(text, reference_date):
    """The last question asks what one of the two people said on that occasion."""
    text = dated_comparison(text, reference_date)[0].strip()
    if not text.endswith(('?', '？')):
        return None
    parts = re.split('[，,。；;！？!?]', text[:-1])
    if len(parts) < 2 or min(len(parts[0].strip()), len(parts[-1].strip())) < 4:
        return None
    cue, question = '，'.join(parts[:-1]).strip(), parts[-1].strip()
    statement = re.match(r'(?P<when>(?:后来|还|又|当时|顺口|顺便|也|记得)*)'
                         r'(?P<speech>我(?:跟你说|和你说|告诉你|说)|'
                         r'你(?:当时|那时|曾经|后来)?(?:跟我说|和我说|告诉我|说)|跟你说|告诉你|跟我说)', question)
    if not statement:
        return None
    speech = statement['speech']
    role = 'assistant' if speech.startswith('你') or speech == '跟我说' else 'user'
    # “你告诉我……” can be a request for a fresh explanation.
    if role == 'assistant' and not statement['when'] and not re.match(r'你(?:当时|那时|曾经|后来)', speech):
        return None
    return cue, question, role


def locate_reported_box(service, query, parts, day, before, session):
    cue, question, role = parts
    scope = replace(query, date_from=day, date_to=day, date_basis='calendar_date')
    docs = [d for d in service.index.load_documents() if d.source_layer == 'event'
            and len(d.event_ids) == 1 and d.date_from <= day <= d.date_to
            and EventRecallIndex._matches_filters(d, scope)]
    if len(docs) < 2:
        return None
    scores = service.semantic_index.score(cue, [d.semantic_text for d in docs])
    ranked = sorted(zip(scores, docs, strict=True), key=lambda item: -item[0])
    score, origin = ranked[0]
    if score < .50 or score - ranked[1][0] < .025:
        return None
    origin_ids = _owned_message_ids(origin)
    neighbors = [(doc, origin_ids.intersection(_owned_message_ids(doc))) for _, doc in ranked[1:]]
    shared = set().union(*(ids for _, ids in neighbors))
    if not shared:
        return None
    cue_terms = _character_grams(cue)
    shared = {r.message_id for r in service.source.read_message_ids(tuple(shared))
              if r.role == role and r.source_kind == 'chat' and r.session_id == session
              and instant(r.timestamp) < before
              and instant(r.timestamp).astimezone(ZoneInfo('Asia/Shanghai')).date().isoformat() == day
              and len(cue_terms.intersection(_character_grams(r.content))) >= 2}
    options = [origin, *(doc for doc, ids in neighbors if shared.intersection(ids))]
    if len(options) < 2:
        return None
    scores = service.semantic_index.score(question, [d.semantic_text for d in options])
    ranked = sorted(zip(scores, options, strict=True), key=lambda item: -item[0])
    score, target = ranked[0]
    if target is origin or score < .50 or score - ranked[1][0] < .025:
        return None
    # The link as well as the answer must still belong to the original exchange.
    for doc in (origin, target):
        _, proofs = nodes_and_proofs(service, doc)
        validate_sources(service, doc, proofs)
    return target.document_id
