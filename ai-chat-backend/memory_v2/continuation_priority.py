"""Separate weak local nominations from the routine review queue."""
from datetime import date, timedelta
import json

from .continuation_replan import active_candidate_filter
from .continuation_semantic import VERSION
from .day_settlement_candidates import DaySettlementCandidatePolicy


DISTANT_FOLLOWUP_SEATS = 3


def followup_order(rows, active_date):
    """Keep the daily selection first; give distant named references follow-up seats."""
    cutoff = (date.fromisoformat(active_date) - timedelta(days=30)).isoformat()
    daily, followups, distant = [], [], []
    for row in rows:
        if row['selection_state'] == 'in_budget':
            daily.append(row)
            continue
        followups.append(row)
        if (row['selector_version'] == VERSION and row['match_active_date'] < cutoff
                and 'shared_named_reference' in json.loads(row['signal_codes_json'])):
            distant.append(row)
    if not distant:
        return rows
    distant.sort(key=lambda r: (-r['local_score'], r['match_active_date'], r['candidate_ref']))
    promoted = distant[:DISTANT_FOLLOWUP_SEATS]
    refs = {r['candidate_ref'] for r in promoted}
    return [*daily, *promoted, *(r for r in followups if r['candidate_ref'] not in refs)]


def reserve_refs(connection, settlement_id):
    # Compare the frozen generation, including judged rows. Finishing a page
    # must not make every runner-up the new best match in turn.
    clause, args = active_candidate_filter(connection, settlement_id)
    return {row[0] for row in connection.execute(f"""
        WITH ranked AS (
            SELECT candidate_ref, source_version_digest, to_event_id, local_score, signal_codes_json,
                   selector_version, selection_state,
                   rank() OVER (PARTITION BY to_event_id ORDER BY local_score DESC) AS position
            FROM day_continuation_candidates c WHERE settlement_id=? AND {clause}
        ), classified AS (
            SELECT *, CASE
                WHEN position>? AND json_array_length(signal_codes_json)=1
                     AND json_extract(signal_codes_json,'$[0]')='full_summary_semantic' THEN 'reserve'
                WHEN EXISTS (SELECT 1 FROM json_each(ranked.signal_codes_json)
                             WHERE value IN ('shared_named_reference','bound_source_context','explicit_continuation_cue'))
                     THEN 'specific'
                ELSE 'ordinary'
            END AS kind
            FROM ranked WHERE selector_version=? AND selection_state='out_of_budget'
        ), compared AS (
            SELECT *, max(local_score) FILTER (WHERE kind='ordinary')
                      OVER (PARTITION BY to_event_id) AS best_ordinary
            FROM classified
        ), issued AS (
            SELECT DISTINCT c.source_version_digest FROM continuation_page_requests r
            JOIN json_each(r.candidate_refs_json) j
            JOIN day_continuation_candidates c ON c.settlement_id=r.settlement_id AND c.candidate_ref=j.value
            WHERE r.settlement_id=?
        )
        SELECT candidate_ref FROM compared
        WHERE (kind='reserve' OR (kind='ordinary' AND local_score < best_ordinary))
        AND source_version_digest NOT IN (SELECT source_version_digest FROM issued)
        """, (settlement_id, *args, DaySettlementCandidatePolicy().max_candidates_per_target, VERSION, settlement_id))}
