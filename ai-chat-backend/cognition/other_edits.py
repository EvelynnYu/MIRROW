"""Compile source-qualified paragraph edits before the existing review/write lane.

Only selected spans can change. Semantic validity still belongs to the model;
this module binds exact targets and exposes the actual removed/added text.
"""
import re
from . import books
from .other_facets import split
from .other_temporal import qualify


def resolve_target(entries, name):
    exact = [entry for entry in entries if entry.get('name') == name]
    if exact:
        return exact[0]
    # Compatibility only within the already resolved person, with a unique
    # exact facet title. No fuzzy name/meaning matching or cross-person lookup.
    matches = [entry for entry in entries if name in dict(split(entry.get('body', ''))[1])]
    return matches[0] if len(matches) == 1 else None


def append_annotations(previous, changes, edits):
    """An addition preserves the classification and scope of retained paragraphs."""
    old = {row['section']: row for row in previous}
    result = []
    for row in changes:
        prior = old.get(row['section'])
        if prior and edits.get(row['section'], {}).get('operation') == 'add':
            contexts = list(dict.fromkeys(x for x in (prior.get('context'), row.get('context')) if x))
            row = {**row, **{key: list(dict.fromkeys(prior.get(key, []) + row.get(key, [])))
                            for key in ('types', 'areas')},
                   **({'context': '\n'.join(contexts)} if contexts else {})}
            if 'habit_dimensions' in prior or 'habit_dimensions' in row:
                row['habit_dimensions'] = list(dict.fromkeys(prior.get('habit_dimensions', []) + row.get('habit_dimensions', [])))
        result.append(row)
    # Without a new annotation an append still preserves explicitly known old
    # classification. Unclassified legacy text remains readable as before.
    selected = {row['section'] for row in result}
    result.extend(row for title, row in old.items() if title not in selected
                  and edits.get(title, {}).get('operation') == 'add')
    return result


def replacement(old, new, operation, *, revision, base_revision, whole=False):
    if not isinstance(operation, dict):
        raise books.BookError('旧认识修订字段需要明确的旧文与理由')
    before, reason = operation.get('old_text'), operation.get('reason')
    if not revision or base_revision != revision:
        raise books.BookError('修订旧认识需要当前书籍 revision')
    if not isinstance(before, str) or not before.strip() or old.count(before) != 1:
        raise books.BookError('修订旧认识需要唯一、逐字匹配的旧段落')
    start = old.index(before); end = start + len(before)
    if (whole and before != old) or (start and old[:start][-2:] != '\n\n') or (
            end < len(old) and old[end:end + 2] != '\n\n'):
        raise books.BookError('修订范围需要完整旧自然段，整体印象需完整旧文')
    if not isinstance(reason, str) or not reason.strip():
        raise books.BookError('修订旧认识需要说明原话支持的修正理由')
    if not isinstance(new, str) or not new.strip():
        raise books.BookError('修订旧认识需要非空修订正文')
    return old[:start] + new + old[end:], {
        'operation': 'replace', 'removed_text': before, 'added_text': new, 'reason': reason.strip()}


def prepare(patch, claims, target, refs, rejected):
    """Return assembled, already-qualified facets and their exact edit receipts."""
    if patch.get('remove_facets'):
        raise books.BookError('段落增量合同不接受隐式整栏撤销，请明确要修订的旧段落')
    old_body = target.get('body', '') if target else ''
    overview, old_facets = split(old_body) if old_body else ('', [])
    revision = target.get('revision') if target else None
    edits, selected, accepted_claims = {}, [], []
    if target and patch.get('overview_mode', 'preserve') == 'replace':
        _, edits['overview'] = replacement(overview, patch.get('overview', ''),
            patch.get('overview_edit') or {}, revision=revision,
            base_revision=patch.get('base_revision'), whole=True)
    for facet, claim in zip(patch.get('facets', []), claims):
        try:
            title, new = qualify(facet, [row for row in refs if row['id'] in facet['reference_ids']])
            if re.search(r'^##\s+', new, flags=re.M):
                raise books.BookError('段落正文不能包含另一个栏目标题')
            old = dict(old_facets).get(title, '')
            operation = facet.get('operation', 'add')
            if operation == 'add':
                if facet.get('old_text'):
                    raise books.BookError('新增段落包含旧文修订字段，需要明确 operation')
                # Exact duplicate is a no-op; semantic duplication stays in review.
                if new == old or new in old.split('\n\n'):
                    continue
                assembled = old + '\n\n' + new if old else new
                edit = {'operation': 'add', 'removed_text': '', 'added_text': new, 'reason': ''}
            elif operation == 'replace':
                assembled, edit = replacement(old, new, facet, revision=revision,
                                             base_revision=patch.get('base_revision'))
                if assembled == old:
                    continue
            else:
                raise books.BookError('认识段落操作需要 add 或 replace')
            if title in edits:
                raise books.BookError('同一栏目本次需要一份明确的段落修订')
            edits[title] = edit
            selected.append({**facet, 'title': title, 'text': assembled})
            accepted_claims.append({**claim, 'after': new, 'edit': edit})
        except books.BookError as exc:
            rejected.append({'candidate_type': 'facet', 'entity_name': patch.get('entity_name') or patch['subject_id'],
                'facet': facet.get('title', ''), 'reason': str(exc), 'reference_ids': facet['reference_ids']})
    return {**patch, 'facets': selected}, accepted_claims, edits


def require_replacement_review(review, raw, units):
    """Bind a replacement decision to the actual removed text and cited source."""
    approved, rejected = [], list(review['rejections'])
    findings = raw.get('findings', [])
    for index in review['approved_indices']:
        unit = units[index]; edit = unit.get('edit', {})
        if edit.get('operation') != 'replace':
            approved.append(index)
            continue
        matches = [f for f in findings if isinstance(f, dict) and f.get('index') == index]
        decision = matches[0].get('replacement') if len(matches) == 1 else None
        sources = {row['n']: row['text'] for row in unit.get('source_focus', [])}
        if (isinstance(decision, dict) and decision.get('old_text') == edit['removed_text']
                and isinstance(decision.get('reason'), str) and decision['reason'].strip()
                and type(decision.get('n')) is int and decision['n'] in sources
                and isinstance(decision.get('quote'), str) and decision['quote'].strip()
                and decision['quote'] in sources[decision['n']]):
            approved.append(index)
        else:
            rejected.append({'index': index, 'reason': '旧段落修订缺少对实际旧文及原话的复核'})
    return {'approved_indices': approved, 'rejections': rejected}
