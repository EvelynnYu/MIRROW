"""Translate flexible model changes into complete, CAS-bound book writes."""
import re
from . import books, digestion_sections, first_pages, other_facets
from .output_repair import parse


_SHORT_ID = re.compile(r'^E[1-9]\d*$')
_VALID_OPS = frozenset({'update', 'merge', 'create', 'first_page_quote'})


def target_key(value, domain):
    value = str(value).strip()
    if domain == 'other' and '/' in value:
        page, section = value.split('/', 1)
        return f'{page.strip()} / {section.strip()}'
    return value


def resolve_target_key(raw_ref, domain, mapping):
    key = target_key(raw_ref, domain)
    if key in mapping:
        return key
    upper = key.upper()
    if _SHORT_ID.fullmatch(upper) and upper in mapping:
        return upper
    if domain == 'other' and '/' in key:
        page, section = key.split('/', 1)
        wanted = (books.title_key(page), books.title_key(section))
        matches = []
        for candidate, info in mapping.items():
            if info is None or _SHORT_ID.fullmatch(candidate) or '/' not in candidate:
                continue
            cand_page, cand_section = candidate.split('/', 1)
            if (books.title_key(cand_page), books.title_key(cand_section)) == wanted:
                matches.append(candidate)
        if len(matches) == 1:
            return matches[0]
    else:
        wanted = books.title_key(key)
        matches = [
            candidate for candidate, info in mapping.items()
            if info is not None and not _SHORT_ID.fullmatch(candidate) and books.title_key(candidate) == wanted
        ]
        if len(matches) == 1:
            return matches[0]
    return key


def _retained_topics(entries, body, *, renames=None):
    from .topics import normalize as normalize_topics, sections as body_sections
    available = {title for title, _ in body_sections(body)}
    kept, seen = [], set()
    for entry in entries:
        if not entry:
            continue
        for row in entry.get('topics', []) or []:
            if not isinstance(row, dict):
                continue
            sec = row.get('section', '')
            if renames and sec in renames:
                sec = renames[sec]
                if sec is None:
                    continue
            if sec in available and sec not in seen:
                kept.append({**row, 'section': sec})
                seen.add(sec)
    return normalize_topics(kept, body) if kept else []


def canonical_target_key(raw_ref, domain, mapping):
    resolved = resolve_target_key(raw_ref, domain, mapping)
    info = mapping.get(resolved)
    if info is None:
        return resolved
    return (info['entry_number'], info.get('section'))


def named_change(change, domain):
    if not isinstance(change, dict) or 'ref' not in change:
        return change
    ref = change['ref']
    if not isinstance(ref, str) or not ref.strip():
        raise books.BookError('ref 需要一个原书题名')
    target = target_key(ref, domain)
    if 'targets' in change:
        supplied = change['targets']
        supplied = supplied if isinstance(supplied, list) else [supplied]
        if len(supplied) != 1 or not isinstance(supplied[0], str) or target_key(supplied[0], domain) != target:
            raise books.BookError('ref 与 targets 指向不同的主题')
    return {**change, 'targets': [target]}


def _as_target_list(value, *, field_name):
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return list(value)
    raise books.BookError(f'{field_name} 需要目标列表或字符串')


def _same_target(a, b, domain, mapping, named):
    if named:
        if not isinstance(a, str) or not isinstance(b, str):
            return False
        ka = canonical_target_key(a, domain, mapping)
        kb = canonical_target_key(b, domain, mapping)
        if isinstance(ka, tuple) and isinstance(kb, tuple):
            return ka == kb
        return resolve_target_key(a, domain, mapping) == resolve_target_key(b, domain, mapping)
    return str(a) == str(b) and type(a) is type(b)


def normalize_change(change, domain, material):
    """Normalize explicit-op and legacy change dicts into a canonical target representation."""
    if not isinstance(change, dict):
        raise books.BookError('认知变更需要对象')
    mapping = material['target_map']
    named = material.get('target_mode') == 'named'
    row = dict(change)
    row.pop('sections', None)
    if 'section' in row and (row['section'] is None or (isinstance(row['section'], str) and not row['section'].strip())):
        row.pop('section')

    if 'op' in row:
        op = row['op']
        if not isinstance(op, str) or op not in _VALID_OPS:
            raise books.BookError('未知变更操作类型 op')
        if op == 'first_page_quote':
            if 'first_page_source' not in row:
                raise books.BookError('初识引文需要 first_page_source')
            if domain != 'other' or not material.get('payload', {}).get('first_page_candidates'):
                raise books.BookError('本次无可摘录的初识人物原话')
            return row
        if op == 'create':
            if 'section' in row or 'edit' in row:
                raise books.BookError('新增主题不能指定小节或局部替换')
            for list_key in ('ids', 'targets'):
                if list_key in row:
                    val = row[list_key]
                    if (isinstance(val, list) and val) or (not isinstance(val, list) and val not in (None, '')):
                        raise books.BookError('新增主题不能指定已有目标')
                    row.pop(list_key)
            if 'id' in row:
                raw_id = row.pop('id')
                if isinstance(raw_id, str) and raw_id.strip():
                    if named and isinstance(canonical_target_key(raw_id, domain, mapping), tuple):
                        raise books.BookError('新增主题不能使用已有主题编号')
                    if not named and raw_id.strip() in mapping:
                        raise books.BookError('新增主题不能使用已有主题编号')
                elif not isinstance(raw_id, bool) and isinstance(raw_id, int) and not named and str(raw_id) in mapping:
                    raise books.BookError('新增主题不能使用已有主题编号')
            if 'ref' in row:
                raw_ref = row.pop('ref')
                if isinstance(raw_ref, str) and raw_ref.strip():
                    resolved_ref = resolve_target_key(raw_ref, domain, mapping) if named else raw_ref.strip()
                    if resolved_ref in mapping:
                        raise books.BookError('新增主题不能指向已有主题')
            if 'new_entity' in row:
                if domain != 'other':
                    raise books.BookError('仅他者书支持登记新人物')
                if row.get('subject_id') not in (None, ''):
                    raise books.BookError('登记新人物时不需要同时填写 subject_id')
                row.pop('subject_id', None)
                raw_title = row.get('title')
                if raw_title is None or (isinstance(raw_title, str) and not raw_title.strip()):
                    row['title'] = '概况'
            raw_title = row.get('title')
            if not isinstance(raw_title, str) or not raw_title.strip():
                raise books.BookError('新增主题请提供 title')
            clean_title = raw_title.strip()
            if domain == 'other' and clean_title == '概况' and isinstance(row.get('subject_id'), str):
                if any(e['subject_id'] == row['subject_id'] for e in material['snapshot']):
                    raise books.BookError('该人物已有概况，修订请用 update')
            row['title'] = clean_title
            row['targets'] = []
            return row
        if 'new_entity' in row:
            raise books.BookError('仅新增 op="create" 可附带 new_entity')
        if op == 'update':
            sources = []
            if 'id' in row:
                raw_id = row.pop('id')
                if named and (not isinstance(raw_id, str) or not raw_id.strip()):
                    raise books.BookError('目标请填写本次原书中的题名或编号')
                sources.append([target_key(raw_id, domain) if named else raw_id])
            if 'ref' in row:
                raw_ref = row.pop('ref')
                if not isinstance(raw_ref, str) or not raw_ref.strip():
                    raise books.BookError('ref 需要一个原书题名')
                sources.append([target_key(raw_ref, domain) if named else raw_ref.strip()])
            for list_key in ('ids', 'targets'):
                if list_key in row:
                    vals = _as_target_list(row.pop(list_key), field_name=list_key)
                    if len(vals) != 1:
                        raise books.BookError('update 只能指定一个目标主题')
                    if named:
                        if not isinstance(vals[0], str) or not vals[0].strip():
                            raise books.BookError('目标请填写本次原书中的题名或编号')
                        vals = [target_key(vals[0], domain)]
                    sources.append(vals)
            if not sources:
                raise books.BookError('update 需要指定目标主题 id 或 ref')
            chosen = sources[0][0]
            for other in sources[1:]:
                if not _same_target(chosen, other[0], domain, mapping, named):
                    raise books.BookError('update 中的多个目标字段指向不同的主题')
            row['targets'] = [chosen]
            return row
        if 'section' in row or 'edit' in row:
            raise books.BookError('归并主题不能同时指定小节或局部替换')
        if 'id' in row or 'ref' in row:
            raise books.BookError('merge 请使用 ids 列表指定归并目标')
        merge_sources = []
        for list_key in ('ids', 'targets'):
            if list_key in row:
                vals = row.pop(list_key)
                if not isinstance(vals, list) or len(vals) < 2:
                    raise books.BookError('merge 需要至少两个目标组成的 ids 或 targets 列表')
                if named:
                    if any(not isinstance(v, str) or not v.strip() for v in vals):
                        raise books.BookError('目标请填写本次原书中的题名或编号')
                    vals = [target_key(v, domain) for v in vals]
                merge_sources.append(vals)
        if not merge_sources:
            raise books.BookError('merge 需要至少两个目标组成的 ids 或 targets 列表')
        chosen = merge_sources[0]
        if len(merge_sources) > 1:
            other = merge_sources[1]
            if len(chosen) != len(other) or any(
                not _same_target(a, b, domain, mapping, named) for a, b in zip(chosen, other)
            ):
                raise books.BookError('ids 与 targets 指向不同的主题')
        row['targets'] = chosen
        return row

    if 'new_entity' in row:
        raise books.BookError('仅新增 op="create" 可附带 new_entity')
    if 'first_page_source' in row or not named:
        return row
    if 'ids' in row:
        raw_ids = row.pop('ids')
        if not isinstance(raw_ids, list):
            raise books.BookError('ids 需要目标列表')
        if any(not isinstance(v, str) or not v.strip() for v in raw_ids):
            raise books.BookError('目标请填写本次原书中的题名或编号')
        norm_ids = [target_key(v, domain) for v in raw_ids]
        if 'targets' in row:
            existing_t = _as_target_list(row['targets'], field_name='targets')
            if len(existing_t) != len(norm_ids) or any(
                not _same_target(a, target_key(b, domain) if isinstance(b, str) else b, domain, mapping, named)
                for a, b in zip(norm_ids, existing_t)
            ):
                raise books.BookError('ids 与 targets 指向不同的主题')
        row['targets'] = norm_ids
    if 'id' in row and 'targets' not in row:
        raw_id = row.pop('id')
        if not isinstance(raw_id, str) or not raw_id.strip():
            raise books.BookError('目标请填写本次原书中的题名或编号')
        id_str = raw_id.strip()
        id_upper = id_str.upper()
        max_short = max((int(k[1:]) for k in mapping if _SHORT_ID.fullmatch(k)), default=0)
        if (domain != 'other' and 'section' not in row and 'edit' not in row
                and _SHORT_ID.fullmatch(id_upper) and id_upper not in mapping
                and int(id_upper[1:]) > max_short
                and isinstance(row.get('ref'), str) and row['ref'].strip()):
            raw_ref = row['ref'].strip()
            resolved_ref = resolve_target_key(raw_ref, domain, mapping)
            title_key_val = books.title_key(raw_ref)
            if resolved_ref not in mapping and not any(books.title_key(e['name']) == title_key_val for e in material['snapshot']):
                explicit_title = row.get('title')
                if isinstance(explicit_title, str) and explicit_title.strip():
                    if books.title_key(explicit_title) != title_key_val:
                        raise books.BookError('ref 与 title 指向不同的新主题名')
                    final_title = explicit_title.strip()
                else:
                    final_title = raw_ref
                row.pop('ref', None)
                row['targets'] = []
                row['title'] = final_title
                return row
        if 'ref' not in row:
            row['targets'] = [target_key(id_str, domain)]
            return row
        named_row = named_change(row, domain)
        target_ref = named_row['targets'][0]
        if not _same_target(id_str, target_ref, domain, mapping, named):
            raise books.BookError('id 与 ref 指向不同的主题')
        return named_row
    if 'id' in row and 'targets' in row:
        raw_id = row.pop('id')
        if not isinstance(raw_id, str) or not raw_id.strip():
            raise books.BookError('目标请填写本次原书中的题名或编号')
        row = named_change(row, domain)
        vals = _as_target_list(row['targets'], field_name='targets')
        if len(vals) != 1 or not _same_target(raw_id.strip(), vals[0], domain, mapping, named):
            raise books.BookError('id 与 targets 指向不同的主题')
        return row
    return named_change(row, domain)


def text(value):
    if not isinstance(value, str) or not value.strip():
        raise books.BookError('认知正文需要非空文本')
    # Some compatible endpoints double-escape all Markdown newlines.
    return (value.replace('\\n', '\n') if '\n' not in value else value).strip()


def edit_source(domain, entry, target):
    if domain == 'other':
        overview, facets = other_facets.split(entry['body'])
        return overview if target['section'] == '概况' else dict(facets)[target['section']]
    return entry['body']


def local_replacement(row, original):
    if 'section' in row:
        if 'edit' in row or 'title' in row or 'body' not in row:
            raise books.BookError('小节修订需指定现有主题、小节和新正文')
        return digestion_sections.replacement(original, row['section'], text(row['body']))
    edit = row['edit']
    if not isinstance(edit, dict) or set(edit) != {'before', 'after'} or any(k in row for k in ('body', 'text', 'content')):
        raise books.BookError('局部修订需要一个对应主题及一组替换文本')
    old, new = text(edit['before']), text(edit['after'])
    start = original.find(old)
    if start < 0 or start != original.rfind(old):
        raise books.BookError('待修改的原句在所选主题中无法唯一定位')
    return start, start + len(old), new


def fold_draft_extensions(rows, domain, material):
    """Pair one full rewrite with one exact continuation of the same named target."""
    by_target = {}
    if material.get('target_mode') != 'named':
        return {}
    normalized_rows = {}
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            continue
        try:
            norm = normalize_change(row, domain, material)
            normalized_rows[index] = norm
            if 'op' in norm and norm['op'] != 'update':
                continue
            targets = norm.get('targets', [])
            if isinstance(targets, str):
                targets = [targets]
            if not isinstance(targets, list) or len(targets) != 1 or not isinstance(targets[0], str):
                continue
            key = canonical_target_key(targets[0], domain, material['target_map'])
            if isinstance(key, tuple):
                by_target.setdefault(key, []).append(index)
        except books.BookError:
            continue  # Leave the original error to per-row review.
    folded = {}
    for indices in by_target.values():
        if len(indices) != 2:
            continue
        first, second = indices
        draft, followup = normalized_rows[first], normalized_rows[second]
        fields = {'op', 'ref', 'targets', 'body', 'reason'}
        if set(draft) - fields or set(followup) - fields - {'section'} or 'section' not in followup:
            continue
        try:
            merged = digestion_sections.extend_draft(text(draft.get('body')), followup['section'],
                                                     text(followup.get('body')))
        except books.BookError:
            continue
        if merged:
            rows[first - 1] = {**draft, 'body': merged}
            folded[first] = second
    return folded


def combine_local_edits(indexed, domain, material, target):
    """Compose individually validated edits at positions in the original text."""
    normalized = {}
    for i, row in indexed.items():
        try:
            normalized[i] = normalize_change(row, domain, material)
        except books.BookError:
            return None, set(indexed)
    if any(not ('edit' in row or 'section' in row)
           or ('op' in row and row['op'] != 'update')
           or set(row) - {'op', 'ref', 'targets', 'section', 'body', 'edit', 'reason'}
           for row in normalized.values()):
        return None, set(indexed)
    if isinstance(target, tuple):
        entry_number, section = target
        mapped = {'entry_number': entry_number, 'section': section}
    else:
        resolved = resolve_target_key(target, domain, material['target_map'])
        mapped = material['target_map'][resolved]
    entry = material['snapshot'][mapped['entry_number'] - 1]
    original = edit_source(domain, entry, mapped)
    spans, conflicts = {}, set()
    for i, row in normalized.items():
        try:
            spans[i] = local_replacement(row, original)
        except books.BookError:
            conflicts.add(i)
    conflicts.update(
        i for i, (a, b, _) in spans.items()
        if any(i != j and a < end and start < b for j, (start, end, _) in spans.items())
    )
    valid = [span for i, span in spans.items() if i not in conflicts]
    if len(valid) < 2:
        return None, conflicts
    body = original
    for start, end, replacement in sorted(valid, reverse=True):
        body = body[:start] + replacement + body[end:]
    canon_ref = next(
        (row.get('ref') or (row['targets'][0] if isinstance(row.get('targets'), list) else row.get('targets'))
         for i, row in normalized.items() if i not in conflicts),
        None,
    )
    fallback_ref = f"{entry['name']} / {mapped['section']}" if domain == 'other' and mapped.get('section') else entry['name']
    return {'targets': [canon_ref or fallback_ref], 'body': body}, conflicts


def prepare(raw, domain, material, *, first_page_notes=None):
    from .provider_contract import require_complete
    if isinstance(raw, dict):
        require_complete(raw)
    value = parse(raw, empty_array_key='changes')
    changes = value.get('changes')
    if not isinstance(changes, list):
        raise books.BookError('认知返回需要 changes 列表')
    snapshot, mapping = material['snapshot'], material['target_map']
    named = material.get('target_mode') == 'named'
    changes = [normalize_change(change, domain, material) for change in changes]
    used, plans, page_changes, pending_new_terms = set(), [], {}, {}
    if domain == 'other' and material.get('payload', {}).get('first_page_candidates'):
        changes, plans = first_pages.prepare(changes, material, first_page_notes if first_page_notes is not None else [])
    for change in changes:
        if not isinstance(change, dict):
            raise books.BookError('认知变更需要对象')
        targets = change.get('targets', [])
        if isinstance(targets, (int, str)) and not isinstance(targets, bool):
            targets = [targets]
        new_ref = None
        if named:
            if not isinstance(targets, list) or any(not isinstance(t, str) for t in targets):
                raise books.BookError('目标请填写本次原书中的题名或编号')
            targets = [resolve_target_key(t, domain, mapping) for t in targets]
            if domain == 'other' and len(targets) == 1 and targets[0] not in mapping and not ('edit' in change or 'section' in change):
                subject = first_pages.new_profile_subject(targets[0], material, change.get('subject_id'))
                if subject is not None:
                    new_ref = targets[0]
                    change = {**change, 'subject_id': subject, 'title': targets[0].split(' / ', 1)[1]}
                    targets = []
            if any(not mapping.get(t) for t in targets):
                location = '编号或人名及栏目' if domain == 'other' else '编号或原题名'
                raise books.BookError(f'未能按{location}唯一定位旧主题；新增主题请用 title')
        elif not isinstance(targets, list) or any(isinstance(n, bool) or str(n) not in mapping for n in targets):
            raise books.BookError('认知目标编号无效')
        targets = [str(n) for n in targets]
        refs = [new_ref] if new_ref else [
            (mapping[t]['entry_number'], mapping[t].get('section')) if named else t for t in targets
        ]
        if len(set(refs)) != len(refs) or used.intersection(refs):
            raise books.BookError('同一主题被重复改写')
        used.update(refs)
        mapped = [mapping[n] for n in targets]
        before = list({m['entry_number']: snapshot[m['entry_number'] - 1] for m in mapped}.values())
        if 'edit' in change or 'section' in change:
            if 'section' in change and (not named or len(mapped) != 1):
                raise books.BookError('小节修订需指定一个现有主题')
            if (not named and domain not in ('other', 'world')) or len(mapped) != 1:
                raise books.BookError('局部修订需要一个对应主题及一组替换文本')
            original = edit_source(domain, before[0], mapped[0])
            start, end, new = local_replacement(change, original)
            body = original[:start] + new + original[end:]
        else:
            body = text(change.get('body', change.get('text', change.get('content'))))
        title = change.get('title') or (mapped[0]['section'] if domain == 'other' and mapped else
                                       before[0]['name'] if before else '')
        if isinstance(title, str):
            title = title.strip()
        if domain == 'other':
            if not isinstance(title, str) or not title or len(title.splitlines()) != 1:
                raise books.BookError('他者书栏目名需要一行非空文字')
        else:
            books.validate_name(title)
        if named and domain == 'world' and len(before) > 1:
            before.sort(key=lambda entry: entry['name'] != title)
        if domain == 'other':
            if len(before) > 1:
                raise books.BookError('他者主题只在同一对象页内归并')
            if not before and change.get('new_entity') is not None:
                if not any(row.get('source_kind') != 'recalled_summary' for row in material.get('source_map', [])):
                    raise books.BookError('缺少当日真实经历，未新建人物档案')
                from . import entity_names, new_entities
                from .other_book import entities
                known = entities()
                spec = new_entities.validate_new_entity(change['new_entity'], known)
                if spec['existing_subject_id']:
                    subject = spec['existing_subject_id']
                    if any(e['subject_id'] == subject for e in snapshot):
                        raise books.BookError('该人物已有他者书页，修订请使用 update')
                    plans[:] = [p for p in plans if not (p['data']['subject_id'] == subject and not p['before'])]
                    page = page_changes.setdefault(subject, {'before': None, 'subject': subject, 'changes': []})
                    page['changes'].append({'sections': [], 'title': title, 'body': body})
                else:
                    norm_name = entity_names.normalize(spec['name'])
                    key = 'new_entity:' + norm_name
                    terms = [norm_name, *(entity_names.normalize(a) for a in spec['aliases'])]
                    for term in terms:
                        owner = pending_new_terms.get(term)
                        if owner is not None and owner != key:
                            raise books.BookError('同批新人物的名称或别名存在冲突，请使用可区分的名称')
                    if key in page_changes:
                        prev_spec = page_changes[key]['new_entity']
                        if prev_spec['type'] != spec['type']:
                            raise books.BookError('同一新人物的类型不一致')
                        prev_spec['aliases'] = list(dict.fromkeys([*prev_spec['aliases'], *spec['aliases']]))
                    else:
                        page_changes[key] = {'before': None, 'subject': '', 'new_entity': spec, 'changes': []}
                    for term in terms:
                        pending_new_terms[term] = key
                    page_changes[key]['changes'].append({'sections': [], 'title': title, 'body': body})
            else:
                subject = before[0]['subject_id'] if before else change.get('subject_id')
                if named and before and change.get('subject_id', subject) != subject:
                    raise books.BookError('提交的人物与所选他者书页不一致')
                from .other_book import entities
                if not isinstance(subject, str) or subject not in entities():
                    raise books.BookError('新增他者认识需要已登记的 subject_id')
                existing = before[0] if before else next((e for e in snapshot if e['subject_id'] == subject), None)
                key = existing['entry_id'] if existing else subject
                page = page_changes.setdefault(key, {'before': existing, 'subject': subject, 'changes': []})
                page['changes'].append({'sections': [m['section'] for m in mapped], 'title': title, 'body': body})
        else:
            if not before:
                duplicate = next((e for e in snapshot if e['body'].strip() == body), None)
                if duplicate:
                    continue
            data = dict(before[0]) if before else {'revision': 'new', 'subject_id': 'k' if domain == 'self' else 'shared',
                'knower_id': 'k', 'kind': {'self': 'self_reflection', 'world': 'fact', 'scp': 'theory'}[domain]}
            data.update(name=title, body=body)
            data['topics'] = _retained_topics(before, body)
            plans.append({'domain': domain, 'before': before, 'data': data})
    for page in page_changes.values():
        entry = page['before']
        overview, facets = other_facets.split(entry['body']) if entry else ('', [])
        replacements = {}
        added = []
        ordered_changes = list(page['changes'])
        if not entry:
            overviews = [c for c in ordered_changes if not c['sections'] and c['title'] == '概况']
            if len(overviews) > 1:
                raise books.BookError('同一人物不能重复新建概况')
            if overviews:
                ordered_changes = [overviews[0], *[c for c in ordered_changes if c is not overviews[0]]]
        for change in ordered_changes:
            sections = change['sections']
            if '概况' in sections or (not overview and not sections):
                overview = ' '.join(change['body'].splitlines())
                replacements.update({s: None for s in sections if s != '概况'})
            elif sections:
                replacements[sections[0]] = (change['title'], change['body'])
                replacements.update({s: None for s in sections[1:]})
            else:
                added.append((change['title'], change['body']))
        final = [replacements.get(title, (title, body)) for title, body in facets]
        final = [section for section in final if section is not None] + added
        body = overview + ''.join(f'\n\n## {title}\n{content}' for title, content in final)
        other_facets.validate(body)
        renames = {old_title: (val[0] if val is not None else None) for old_title, val in replacements.items()}
        if page.get('new_entity'):
            spec = page['new_entity']
            data = {
                'name': spec['name'],
                'revision': 'new',
                'subject_id': '',
                'knower_id': 'k',
                'kind': 'interpretation',
                'body': body,
                'topics': [],
            }
            plans.append({
                'domain': 'other',
                'before': [],
                'data': data,
                'new_entity': {
                    'name': spec['name'],
                    'type': spec['type'],
                    'aliases': list(spec['aliases']),
                },
            })
        else:
            from .other_book import entities
            data = dict(entry) if entry else {'name': entities()[page['subject']]['name'], 'revision': 'new',
                'subject_id': page['subject'], 'knower_id': 'k', 'kind': 'interpretation'}
            data.update(body=body)
            data['topics'] = _retained_topics([entry] if entry else [], body, renames=renames)
            plans.append({'domain': 'other', 'before': [entry] if entry else [], 'data': data})
    titles = set()
    for plan in plans:
        data, before = plan['data'], plan['before']
        key = books.title_key(data['name'])
        if key in titles or any(books.title_key(e['name']) == key and e['entry_id'] not in
                               {r['entry_id'] for r in before} for e in snapshot):
            raise books.BookError('目标标题已有独立主题，请明确归并目标')
        titles.add(key)
    return [p for p in plans if len(p['before']) != 1 or p['data']['name'] != p['before'][0]['name']
            or p['data']['body'] != p['before'][0]['body']]
