"""Separate bulky rejected-candidate detail from the recall receipt, losslessly."""
from __future__ import annotations

import json
from typing import Any, Mapping, Sequence


def split_candidate_details(candidates: Sequence[Mapping[str, Any]], *, max_chars: int):
    rows = [dict(row) for row in candidates]
    if len(json.dumps(rows, ensure_ascii=False, separators=(',', ':'), default=str)) <= max_chars:
        return rows, []
    details = []
    for index, row in enumerate(rows):
        if row.get('decision') != 'eliminated':
            continue
        rank = int(row.get('rank', index + 1))
        details.append((rank, row))
        compact = {key: row[key] for key in (
            'rank', 'decision', 'reason', 'summary_selected', 'evidence_selected',
            'retrieval_decision', 'source_layer', 'document_id', 'date_from', 'date_to',
            'score', 'lexical_score', 'fuzzy_score', 'semantic_score', 'context_score',
            'support_level', 'support_reason', 'matched_terms', 'lexical_support_allowed',
        ) if key in row}
        text = str(row.get('display_text') or '\n'.join(row.get('summaries') or ()))
        source_ids = list(row.get('source_message_ids') or ())
        compact.update(rank=rank, detail_available=True, display_text=text[:240],
                       display_text_truncated=len(text) > 240,
                       source_message_ids=source_ids[:3],
                       omitted_source_message_id_count=(max(0, len(source_ids) - 3)
                           + int(row.get('omitted_source_message_id_count') or 0)))
        rows[index] = compact
    return rows, details
