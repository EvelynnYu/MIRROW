"""Complete experiences and stable, locally mapped book themes."""
from . import books, first_pages, other_facets
from .book_materials import project_snapshot
from .digestion_prompt import book_opening


def current_brief():
    from . import brief
    raw = brief._read()
    if not raw:
        return {}
    return {'source_date': raw['source_date'],
        'identities': [{k: row[k] for k in ('subject_id', 'name', 'aliases') if k in row} for row in raw['identities']],
        'capsules': [{'subject_id': cap['subject_id'], 'scope': cap['scope'],
            'points': [{k: point[k] for k in ('text', 'source_voice', 'temporal') if k in point}
                       for point in cap['points']]} for cap in raw['capsules']]}


def sources(*groups):
    by_id = {}
    for group in groups:
        for row in group:
            previous = by_id.get(row['id'])
            if previous is not None:
                differences = {k for k in previous.keys() | row.keys() if previous.get(k) != row.get(k)}
                if differences - {'source_kind'}:
                    raise books.BookError('同一认知来源有不同正文，保留原件等待核对')
                continue
            by_id[row['id']] = row
    return sorted(by_id.values(), key=lambda row: (row.get('timestamp', ''), row['id']))


def daily_sources(messages, *groups):
    from .maintenance_sources import sources as project
    primary = project(messages, include_wander_activities=True)
    # A saved impression and the event fact have different speakers. Keep the
    # message id for the fact and bind the attributed impression to its origin.
    scoped = primary
    return sources(scoped, *groups)


def prepare(domain, evidence, memory, brief, source_date, findings=()):
    snapshot = project_snapshot({domain: books.catalog(domain)})[domain]
    entries, mapping = [], {}
    for number, entry in enumerate(snapshot, 1):
        if domain == 'other':
            overview, facets = other_facets.split(entry['body'])
            sections = [('概况', overview), *facets]
        else:
            sections = [(entry['name'], entry['body'])]
        for title, body in sections:
            if not body:
                continue
            ref = f"{entry['name']} / {title}" if domain == 'other' else title
            entries.append({'ref': ref, 'body': body, 'subject_id': entry['subject_id']})
            # A display-name collision is ambiguous even if both entries are live.
            mapping[ref] = None if ref in mapping else {
                'entry_number': number, 'entry_name': entry['name'],
                'section': title if domain == 'other' else None}
    space = sources(evidence, [dict(row, speaker='recalled_background', source_kind='recalled_summary',
        identity_basis='已召回的旧认知摘要，属于背景；不是当天新增原话') for row in memory])
    projected = [{'n': n, **{k: row[k] for k in ('speaker', 'text', 'timestamp', 'active_date',
        'source_kind', 'identity_basis', 'generation_model', 'source_complete', 'date') if k in row}}
        for n, row in enumerate(space, 1)]
    numbers = {row['id']: n for n, row in enumerate(space, 1)}
    for row, item in zip(space, projected):
        if row.get('origin_message_id') in numbers:
            item['same_event_as'] = numbers[row['origin_message_id']]
    payload = {'reflection_focus': book_opening(domain), 'source_date': source_date, 'book': domain,
               'sources': projected, 'entries': entries, 'cognition_brief': brief}
    if domain == 'other':
        from .other_book import entities
        known = entities()
        payload['known_subjects'] = list(known.values())
        candidates = first_pages.candidates(known, snapshot, projected, source_date)
        if candidates:
            payload['first_page_candidates'] = candidates
    if findings:
        payload['habit_findings'] = findings
    return {'snapshot': snapshot, 'target_mode': 'named', 'target_map': mapping, 'source_map': space, 'payload': payload}
