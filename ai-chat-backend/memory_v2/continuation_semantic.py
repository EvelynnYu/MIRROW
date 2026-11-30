"""Local whole-summary nomination; occurrence identity remains a model judgment."""
from __future__ import annotations

import math
import re

VERSION = 'day-settlement-candidates-v10-semantic'
ASSEMBLER_VERSION = 'day-settlement-assembler-v4-semantic'
START_DATE = '2026-10-31'


def source_contexts(connection, source, events):
    """Use only the event's already-bound source parts, never a guessed neighbour."""
    from .continuation_evidence import manifest, SourceBoundContinuationModel
    material = SourceBoundContinuationModel(source, None)._material(
        manifest(connection, {e.ref: e for e in events}))
    messages = {m['ref']: m for m in material['sources']}
    result = {}
    for evidence in material['event_evidence']:
        parts = evidence.get('owned_parts', evidence['sources'])
        lines = []
        seen = set()
        for part in parts:
            message = messages[part['ref']]
            text = part.get('text')
            if text is None:
                start, end = part.get('span_start'), part.get('span_end')
                text = message['text'][start:end] if start is not None and end is not None else message['text']
            key = (part['ref'], part.get('span_start'), part.get('span_end'))
            if key not in seen:
                lines.append(f"{message['time']} {message['role']}: {text}")
                seen.add(key)
        result[evidence['event_ref']] = '\n'.join(lines)
    return result


class SemanticContinuationScreen:
    """Score each target against all historical nodes using the existing cache."""
    def __init__(self, events, scorer, contexts=None):
        if scorer is None:
            raise ValueError('continuation_semantic_not_ready')
        from .continuation_content import common_content_terms, event_terms
        from .day_settlement_candidates import _GENERIC_TERMS, _CONTINUATION_CUES
        self.events = tuple(events)
        self.positions = {e.ref: i for i, e in enumerate(self.events)}
        self.texts = tuple(e.summary for e in self.events)
        ignored = common_content_terms(self.events) | _GENERIC_TERMS | set(_CONTINUATION_CUES)
        self.terms = {e.ref: event_terms(e) - ignored for e in self.events}
        self.titles = {e.ref: self._titles(e.summary) for e in self.events}
        self.scorer, self.contexts = scorer, contexts or {}
        self._target_ref, self._target_scores = None, None

    @staticmethod
    def _titles(text):
        return {re.sub(r'\s+', ' ', s).strip().casefold()
                for s in re.findall(r'《([^《》\n]{2,80})》', text)}

    def _values(self, query, texts):
        values = list(self.scorer(query, texts))
        if len(values) != len(texts) or any(not math.isfinite(float(v)) for v in values):
            raise ValueError('continuation_semantic_scores_invalid')
        return values

    def _target(self, target):
        from .continuation_content import event_terms
        if self._target_ref == target.ref:
            return self._target_scores
        # Selection visits all old nodes for one new box before advancing.
        self._target_ref, self._target_scores = None, None
        direct = self._values(target.summary, self.texts)
        context = self.contexts.get(target.ref, '')
        support = {}
        if context:
            eligible = [i for i, score in enumerate(direct) if score < .70]
            if eligible:
                support = dict(zip(eligible, self._values(context, [self.texts[i] for i in eligible])))
        self._target_scores = direct, support, self._titles(target.summary), event_terms(target)
        self._target_ref = target.ref
        return self._target_scores

    def screen(self, earlier, target):
        from .day_settlement_candidates import SettlementPairScreening
        if (earlier.source_scope_ids and target.source_scope_ids
                and not set(earlier.source_scope_ids).intersection(target.source_scope_ids)):
            return SettlementPairScreening(0., (), False)
        direct, context, titles, terms = self._target(target)
        index = self.positions[earlier.ref]
        score = float(direct[index])
        named = bool(self.titles[earlier.ref] & titles)
        anchor = bool(self.terms[earlier.ref] & terms)
        source_score = float(context.get(index, 0.))
        supported = named or score >= .70 or (anchor and score >= .60) or source_score >= .78
        signals = ('full_summary_semantic',)
        if named:
            signals += ('shared_named_reference',)
        if source_score >= .78:
            signals += ('bound_source_context',)
        rank = max(score, .75 if named else 0., source_score if source_score >= .78 else 0.)
        return SettlementPairScreening(round(max(0., min(1., rank)), 4), signals, supported)
