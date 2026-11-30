"""Bind whole-theme revisions to current sections and reuse the existing writer."""
from . import books
from .other_facets import split


def stable(item, refs, subject_id, entity, basis):
    # Temporal strength is assessed in the existing semantic review, not by day count.
    return item.get('stability', 'tentative') in ('stable', 'tentative')


def prepare(patch, claims, target, refs, rejected):
    if patch.get('remove_facets'):
        raise books.BookError('主题归并使用 replace_titles 指定原栏目')
    old = dict(split(target.get('body', '') if target else '')[1])
    used, edits, facets, chosen, removed = set(), {}, [], [], []
    for facet, claim in zip(patch.get('facets', []), claims):
        try:
            title = facet['title'].strip()
            titles = facet.get('replace_titles', [title] if title in old else [])
            if (not isinstance(titles, list) or any(not isinstance(t, str) or t not in old for t in titles)
                    or len(titles) != len(set(titles)) or used.intersection(titles)
                    or title in edits or (title in old and title not in titles)):
                raise books.BookError('主题修订需要明确且不重叠的原栏目')
            if not isinstance(facet.get('reason'), str) or not facet['reason'].strip():
                raise books.BookError('主题整理需要简短变化说明')
            text = facet['text'].strip()
            if len(split(text)[1]):
                raise books.BookError('一个主题正文不能夹带另一个二级栏目')
            used.update(titles)
            if titles == [title] and old[title] == text:
                continue
            edits[title] = {'operation': 'revise_theme', 'sections': titles,
                           'removed_text': '\n\n'.join(old[t] for t in titles),
                           'added_text': text, 'reason': facet['reason']}
            facets.append({**facet, 'title': title, 'text': text})
            chosen.append({**claim, 'section': title, 'after': text})
            removed.extend(titles)
        except books.BookError as exc:
            rejected.append({'candidate_type': 'facet', 'entity_name': patch.get('entity_name', ''),
                             'facet': facet.get('title', ''), 'reason': str(exc),
                             'reference_ids': facet.get('reference_ids', [])})
    return {**patch, 'facets': facets, 'remove_facets': removed}, chosen, edits


async def review(entries, entities, snapshot, material, llm, *, source_date, run_id):
    from .other_analysis import _old_entry, _render
    from .other_theme_contract import REVIEW, VERSION
    from .maintenance_sources import model_materials
    from .prompt_request import CognitionPrompt
    from .output_repair import run
    from .subjective_themes import review as validate_review
    units = []
    numbers = {r['id']: i for i, r in enumerate(material, 1)}
    for i, entry in enumerate(entries):
        old = _old_entry(snapshot, entry)
        before = old['body'] if old else ''
        old_overview, _ = split(before)
        overview, _ = split(entry['body'])
        if overview != old_overview:
            units.append({'entry_index': i, 'facet': 'overview', 'before': old_overview, 'after': overview,
                          'sections': [], 'entry_before': before, 'entry_after': entry['body']})
        for title, edit in entry.get('edits', {}).items():
            units.append({'entry_index': i, 'facet': title, 'before': edit['removed_text'],
                          'after': edit['added_text'], 'reason': edit['reason'], 'sections': edit['sections'],
                          'entry_before': before, 'entry_after': entry['body']})
    for unit in units:
        entry = entries[unit['entry_index']]
        claims = [entry.get('overview_provenance', {})] if unit['facet'] == 'overview' else [
            c for c in entry.get('theme_claims', []) if c['section'] == unit['facet']]
        unit['reference_ids'] = list(dict.fromkeys(numbers[mid] for c in claims
                                                   for mid in c.get('reference_ids', []) if mid in numbers))
    if not units:
        return [], [], []
    decision = await run(CognitionPrompt(REVIEW,
        {'evidence': model_materials(material), 'candidates': [{'index': i, 'subject_id': entries[u['entry_index']]['subject_id'], **u}
                                                            for i, u in enumerate(units)]},
        stage='other_review', source_date=source_date, run_id=run_id, shared_material_keys=('evidence',)),
        llm, lambda raw: validate_review(raw, len(units)), binding={'contract': VERSION})
    kept = []
    from .topics import carry_annotations, merge_annotations
    for i, entry in enumerate(entries):
        selected = [units[n] for n in decision['approved_indices'] if units[n]['entry_index'] == i]
        if not selected:
            continue
        old = _old_entry(snapshot, entry)
        if old is None and not any(u['facet'] == 'overview' for u in selected):
            continue
        before = old['body'] if old else ''
        overview = next((u['after'] for u in selected if u['facet'] == 'overview'), split(before)[0])
        facets = [{'title': u['facet'], 'text': u['after']} for u in selected if u['facet'] != 'overview']
        removed = [t for u in selected for t in u['sections']]
        body = _render(overview, facets, before, 'replace', _qualified=True,
                       _preserve_order=True, remove_facets=removed)
        titles = {u['facet'] for u in selected}
        topics = merge_annotations(carry_annotations(old.get('topics', []) if old else [], before, body),
                                  [t for t in entry.get('topics', []) if t['section'] in titles], body)
        refs = {n for u in selected for n in u['reference_ids']}
        kept.append({**entry, 'body': body, 'topics': topics,
                     'reference_ids': [r['id'] for n, r in enumerate(material, 1) if n in refs],
                     'remove_facets': removed,
                     'theme_claims': [c for c in entry.get('theme_claims', []) if c['section'] in titles],
                     'edits': {t: e for t, e in entry.get('edits', {}).items() if t in titles}})
    subjects = {e['subject_id'] for e in kept}
    rejected = [{**r, 'facet': units[r['index']]['facet'],
                 'entity_name': entries[units[r['index']]['entry_index']]['entity_name']} for r in decision['rejections']]
    return kept, [e for e in entities if e['id'] in subjects], rejected
