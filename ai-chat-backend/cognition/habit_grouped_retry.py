"""Project a failed candidate review onto its complete request-owned sources."""


def material(payload, pending):
    requested = {row['q'] for row in pending}
    requests = [row for row in payload['habit_review_requests'] if row['q'] in requested]
    source_numbers = {n for row in requests for n in row['sources']}
    return {**payload, 'habit_review_requests': requests, 'candidates': pending,
            'messages': [row for row in payload['messages'] if row['n'] in source_numbers]}


def extraction_drafts(raw, errors, requests, selected, snapshot):
    """Recover a located old-book candidate; its rejected references stay in raw."""
    from . import habit_once as once, habit_local_contract as local
    failed = {e['candidate'] for values in errors.values() for e in values
              if e['code'] == 'habit_reference_out_of_scope'}
    result = []
    for index, row in enumerate(once.object_rows(raw, 'candidates'), 1):
        if index not in failed:
            continue
        q = row['q']
        found, rejected = once.candidates({'candidates': [row]},
            local.choices(requests[q - 1], snapshot), selected)
        if rejected:
            continue
        for item in found:
            result.append({**item, 'candidate': index, 'q': q,
                'sources': [n for n in item['sources']
                            if selected[n - 1]['id'] in requests[q - 1]['reference_ids']]})
    return result


def resolve_unknown_candidates(errors, first_raw, first_rows, recovered):
    """An explicit later review can finish a draft absent from the first scope."""
    from .habit_once import object_rows
    expected = {row['candidate'] for row in first_rows}
    checks = object_rows(first_raw, 'reviews')
    if any(not isinstance(row, dict) or type(row.get('candidate')) is not int for row in checks):
        return errors
    unknown = {row['candidate'] for row in checks} - expected
    if not unknown or not unknown <= {row['candidate'] for row in recovered}:
        return errors
    return {q: [e for e in rows if e['code'] != 'habit_review_unknown_candidate']
            for q, rows in errors.items()}
