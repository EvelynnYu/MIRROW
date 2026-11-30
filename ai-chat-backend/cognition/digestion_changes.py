"""Translate flexible model changes into complete, CAS-bound book writes."""
import re
from . import books, first_pages, other_facets
from .output_repair import parse


def target_key(value, domain):
    value = str(value).strip()
    if domain == 'other' and '/' in value:
        page, section = value.split('/', 1)
        return f'{page.strip()} / {section.strip()}'
    return value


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


def text(value):
    if not isinstance(value, str) or not value.strip():
        raise books.BookError('认知正文需要非空文本')
    # Some compatible endpoints double-escape all Markdown newlines.
    return (value.replace('\\n', '\n') if '\n' not in value else value).strip()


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
    if named:
        changes = [named_change(change, domain) for change in changes]
    used, plans, page_changes = set(), [], {}
    if domain == 'other' and material.get('payload', {}).get('first_page_candidates'):
        changes, plans = first_pages.prepare(changes, material, first_page_notes if first_page_notes is not None else [])
    for change in changes:
        if not isinstance(change, dict):
            raise books.BookError('认知变更需要对象')
        targets = change.get('targets', [])
        if isinstance(targets, (int, str)) and not isinstance(targets, bool):
            targets = [targets]
        if named:
            if not isinstance(targets, list) or any(not isinstance(t, str) for t in targets):
                raise books.BookError('目标请填写本次原书中的题名')
            targets = [target_key(t, domain) for t in targets]
            if any(not mapping.get(t) for t in targets):
                location = '人名及栏目' if domain == 'other' else '原题名'
                raise books.BookError(f'未能按{location}唯一定位旧主题；新增主题请用 title')
        elif not isinstance(targets, list) or any(isinstance(n, bool) or str(n) not in mapping for n in targets):
            raise books.BookError('认知目标编号无效')
        targets = [str(n) for n in targets]
        if len(set(targets)) != len(targets) or used.intersection(targets):
            raise books.BookError('同一主题被重复改写')
        used.update(targets)
        mapped = [mapping[n] for n in targets]
        before = list({m['entry_number']: snapshot[m['entry_number'] - 1] for m in mapped}.values())
        if 'edit' in change:
            edit = change['edit']
            if ((not named and domain not in ('other', 'world')) or len(mapped) != 1 or not isinstance(edit, dict)
                    or set(edit) != {'before', 'after'} or any(k in change for k in ('body', 'text', 'content'))):
                raise books.BookError('局部修订需要一个对应主题及一组替换文本')
            original = before[0]['body']
            if domain == 'other':
                overview, facets = other_facets.split(original)
                section = mapped[0]['section']
                original = overview if section == '概况' else dict(facets)[section]
            old, new = text(edit['before']), text(edit['after'])
            if old not in original or original.find(old) != original.rfind(old):
                raise books.BookError('待修改的原句在所选主题中无法唯一定位')
            body = original.replace(old, new, 1)
        else:
            body = text(change.get('body', change.get('text', change.get('content'))))
        if named and domain == 'theory' and any(re.search(r'^#{2,6}\s+\S', e['body'], re.M) for e in before):
            if not re.search(r'^#{2,6}\s+\S', body, re.M):
                raise books.BookError('此次改写会移除理论页的全部分节；局部变化可用原句修订')
        title = change.get('title') or (mapped[0]['section'] if domain == 'other' and mapped else
                                       before[0]['name'] if before else '')
        if domain == 'other':
            if not isinstance(title, str) or not title.strip() or len(title.splitlines()) != 1 or title != title.strip():
                raise books.BookError('他者书栏目名需要一行非空文字')
        else:
            books.validate_name(title)
        if named and domain == 'world' and before and title not in targets:
            raise books.BookError('世界书修订或归并需要沿用一个所选事实的原题名')
        if named and domain == 'world' and len(before) > 1:
            before.sort(key=lambda entry: entry['name'] != title)
        if domain == 'other':
            if len(before) > 1:
                raise books.BookError('他者主题只在同一对象页内归并')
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
                'knower_id': 'k', 'kind': {'self': 'self_reflection', 'world': 'fact', 'theory': 'theory'}[domain]}
            data.update(name=title, body=body)
            # Annotations for rewritten passages are derived from retained text.
            data.pop('topics', None)
            plans.append({'domain': domain, 'before': before, 'data': data})
    for page in page_changes.values():
        entry = page['before']
        overview, facets = other_facets.split(entry['body']) if entry else ('', [])
        replacements = {}
        added = []
        for change in page['changes']:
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
        from .other_book import entities
        data = dict(entry) if entry else {'name': entities()[page['subject']]['name'], 'revision': 'new',
            'subject_id': page['subject'], 'knower_id': 'k', 'kind': 'interpretation'}
        data.update(body=body); data.pop('topics', None)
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
