"""First encounters in the other book use the person's own attributed words."""
from . import books
from .social_identity import EXTERNAL_PERSON_SOURCES


def candidates(known, snapshot, projected, source_date):
    without_page = known.keys() - {entry['subject_id'] for entry in snapshot}
    by_speaker = {}
    for row in projected:
        speaker = row.get('speaker')
        if (speaker in without_page and row.get('source_kind') in EXTERNAL_PERSON_SOURCES
                and row.get('active_date') == source_date and row.get('source_complete', True)
                and row.get('text', '').strip()):
            by_speaker.setdefault(speaker, []).append(row['n'])
    return [{'subject_id': speaker, 'name': known[speaker]['name'], 'sources': numbers}
            for speaker, numbers in by_speaker.items()]


def _plan(change, material, by_number):
    n = change['first_page_source']
    if type(n) is not int or n not in by_number:
        raise books.BookError('引用不在本次初识原话中')
    person = by_number[n]
    source = material['source_map'][n - 1]
    quote = change.get('quote')
    if (not isinstance(quote, str) or not quote.strip() or quote.strip() not in source['text']
            or source['speaker'] != person['subject_id']
            or change.get('subject_id', source['speaker']) != source['speaker'] or change.get('targets')):
        raise books.BookError('引文与人物原话不符')
    setting = '在一次有来源记录的交流中'
    excerpt = ' '.join(quote.strip().splitlines())
    body = f'{setting}，我记得{person["name"]}说过：“{excerpt}”'
    return {'domain': 'other', 'before': [], 'evidence_ids': [source['id']],
            'data': {'name': person['name'], 'subject_id': person['subject_id'], 'knower_id': 'assistant',
                     'basis': 'observed', 'kind': 'interpretation', 'revision': 'new', 'body': body}}


def prepare(changes, material, notes):
    offered = material['payload']['first_page_candidates']
    by_number = {n: person for person in offered for n in person['sources']}
    subjects = {person['subject_id'] for person in offered}
    ordinary, selected, unsourced = [], {}, {}
    for i, change in enumerate(changes, 1):
        if isinstance(change, dict) and 'first_page_source' in change:
            try:
                plan = _plan(change, material, by_number)
                subject = plan['data']['subject_id']
                if subject in selected:
                    raise books.BookError('该人物已有本轮初识引文')
                selected[subject] = plan
            except books.BookError as exc:
                notes.append({'change': i, 'reason': str(exc)})
        elif (isinstance(change, dict) and not change.get('targets')
              and isinstance(change.get('subject_id'), str) and change['subject_id'] in subjects):
            unsourced[change['subject_id']] = i
        else:
            ordinary.append(change)
    for subject, i in unsourced.items():
        if subject not in selected:
            notes.append({'change': i, 'subject_id': subject, 'reason': '缺少初识原话'})
    return ordinary, list(selected.values())
