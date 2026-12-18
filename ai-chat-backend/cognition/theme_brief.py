"""Incremental summaries of current book themes; source prose is never rewritten."""
import copy
import json
import re
from datetime import datetime
from . import books, theme_units
from .profile_scopes import SCOPES, CAPSULE_LIMITS, empty_capsules
from .prompt_request import CognitionPrompt
from .output_repair import ContractError, parse, run

VERSION = 'cognition-brief-v24'
CONTRACT = '''把现行认知书的 changed_themes 归纳成适合 AI 日常使用的简版认识。
每个主题形成少量完整、自然、有辨识度的认识。可以概括、融合重复表达；保留改变含义的条件、例外、主观分量与时间范围，不改变主体、不虚构事实、不把临时经历写成永久规律。事件细节只在解释认识确有必要时保留。
sources 是完整相关书页，帮助理解同页语境；只有 changed_themes 是本轮需整理的主题。一个主题的一般认识与特定领域认识可分别成项，已覆盖的意思无需重复。
正文不需要引文、材料编号或审核说明。时间限定与发生背景（如某月、某段时间或某次事件后）直接自然写进正文句子里。
六种 scope：general 整体认识，writing 创作审美，life_rhythm 生活规律，music 音乐，gaming 游戏，social 交往。self 是 AI 自我认识，other 是 AI 的他者理解，world 是已记录事实，保留各自性质。
每项通常一两句话；必要条件完整时可更长。priority 为 0 到 100，表达其日常使用价值，程序按此安排篇幅。每个主题恰好返回一项；没有适合常驻的认识时 points:[]。
输出 {"summaries":[{"theme":1,"points":[{"scope":"general","text":"归纳后的完整认识","priority":70,"temporal":{"period":"unspecified","as_of":"","review_after":""}}]}]}。
temporal.period 可填 longstanding/recent/unspecified（拿不准用 unspecified）；as_of 和 review_after 为可选 YYYY-MM-DD 日期，不明确就留空字符串。
每个主题只归纳认识正文，并在交稿前自行核对主语、适用范围和例外是否准确。'''
REVIEW = 'single-pass-v24'


def summary_object(raw):
    """Read one complete summary payload, without reconstructing any theme."""
    from structured_json_text import extract_json_object
    from .provider_contract import require_complete
    if isinstance(raw, dict) and 'content' in raw:
        require_complete(raw)
        raw = raw['content']
    return extract_json_object(raw, allow_list_key='summaries', allow_missing_summary_bracket=True)


def validate(raw, changed):
    value = summary_object(raw)
    rows = value.get('summaries')
    expected = set(range(1, len(changed) + 1))
    if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        raise ContractError('theme_brief_structure', '简版主题结果需要列表')
    numbers = [r.get('theme') for r in rows]
    if (any(type(n) is not int for n in numbers) or len(set(numbers)) != len(numbers)
            or not set(numbers) <= expected or (expected and not numbers)):
        raise ContractError('theme_brief_coverage', '简版主题编号无效、重复或全部缺失')
    result = []
    for row in rows:
        unit = changed[row['theme'] - 1]
        try:
            result.append(validate_theme(row, unit))
        except ContractError as exc:
            result.append({'binding': theme_units.binding(unit), 'pending': {'code': exc.code, 'message': str(exc)}})
    return result


def _iso_date_or_empty(value):
    if not isinstance(value, str) or not value.strip():
        return ''
    text = value.strip()
    try:
        from datetime import date as _date
        return text if _date.fromisoformat(text).isoformat() == text else ''
    except ValueError:
        return ''


def validate_point(point, unit):
    if not isinstance(point, dict) or not isinstance(point.get('text'), str) or not point['text'].strip():
        raise ContractError('theme_brief_point', '正文需非空文本')
    raw_scope = str(point.get('scope') or '').strip().casefold()
    scope = raw_scope if raw_scope in SCOPES else 'general'
    raw_priority = point.get('priority', 50)
    priority = max(0, min(100, raw_priority)) if type(raw_priority) is int else 50
    raw_temporal = point.get('temporal')
    period, as_of, review_after = 'unspecified', '', ''
    if isinstance(raw_temporal, dict):
        cand_period = str(raw_temporal.get('period') or '').strip().casefold()
        if cand_period in ('longstanding', 'recent', 'unspecified'):
            period = cand_period
        as_of = _iso_date_or_empty(raw_temporal.get('as_of', ''))
        review_after = _iso_date_or_empty(raw_temporal.get('review_after', ''))
        if period == 'recent' and not as_of:
            period = 'unspecified'
        if period != 'recent':
            as_of = ''
            review_after = ''
        elif review_after and review_after < as_of:
            review_after = ''
    timing = {'period': period, 'as_of': as_of, 'review_after': review_after}
    return {'text': point['text'].strip(), 'scope': scope,
            'priority': priority, 'temporal': timing,
            'source_voice': unit['domain'], 'summary': True,
            'references': [unit['reference']], 'theme_bindings': [theme_units.binding(unit)]}


def validate_theme(row, unit):
    points = row.get('points')
    if not isinstance(points, list):
        raise ContractError('theme_brief_points', 'points 需要列表，没有常驻认识时填空列表')
    selected, skipped = [], []
    for index, point in enumerate(points, 1):
        try:
            selected.append(validate_point(point, unit))
        except ContractError as exc:
            skipped.append({'index': index, 'code': exc.code, 'message': str(exc)})
    if skipped and not selected:
        raise ContractError(skipped[0]['code'], skipped[0]['message'])
    result = {'binding': theme_units.binding(unit), 'subject_id': unit['subject_id'], 'points': selected}
    if skipped:
        result['skipped_points'] = skipped
    return result


def review_result(raw, candidates):
    from .review_receipt import parse as decisions
    try:
        value = parse(raw)
        _, approved, rejected = decisions(value, len(candidates))
    except (books.BookError, ValueError, TypeError, KeyError) as exc:
        raise ContractError('theme_brief_review', '简版审核需完整覆盖本次候选') from exc
    return list(approved), rejected


def pack(cache):
    capsules = empty_capsules()
    eligible = {(c['subject_id'], c['scope']): [] for c in capsules}
    for row in cache:
        for point in row['points']:
            key = (row['subject_id'], point['scope'])
            if key in eligible:
                eligible[key].append(point)
    omissions = []
    for capsule in capsules:
        key = (capsule['subject_id'], capsule['scope'])
        used, seen, omitted = 0, set(), 0
        for point in sorted(eligible[key], key=lambda p: -p['priority']):
            if point['text'] in seen:
                continue
            seen.add(point['text'])
            if used + len(point['text']) > CAPSULE_LIMITS[capsule['scope']]:
                omitted += 1
                continue
            capsule['points'].append(point)
            used += len(point['text'])
        omissions.append({'subject_id': key[0], 'scope': key[1], 'point_count': omitted})
    return capsules, omissions


def identities(previous, rows, units):
    """Carry approved names only along their original subject and source."""
    previous = previous or {}
    old = {i['subject_id']: i for i in previous.get('identities', [])}
    # Before per-name bindings, the saved references identified whole pages.
    old_refs = {(s['domain'], s['entry_id'], s['revision']): s['n'] for s in previous.get('sources', [])}
    legacy_refs = {r['n']: old_refs.get((r['domain'], r['entry_id'], r['revision'])) for r in rows}
    result = []
    for sid in ('k', 'human'):
        prior = old.get(sid, {})
        canonical = books.SUBJECTS[sid]
        bindings = {}
        related = {}
        for name in dict.fromkeys([prior.get('name', canonical), *prior.get('aliases', [])]):
            by_name = prior.get('name_bindings')
            keys = {b['key'] for b in by_name.get(name, [])} if by_name is not None else None
            for unit in units:
                if unit['subject_id'] != sid or name not in unit['name'] + '\n' + unit['body']:
                    continue
                if keys is not None:
                    if unit['key'] not in keys:
                        continue
                elif legacy_refs.get(unit['reference']) not in prior.get('references', []):
                    continue
                bindings.setdefault(name, []).append(theme_units.binding(unit))
                related[unit['key']] = unit
        name = prior.get('name') if prior.get('name') in bindings else canonical
        result.append({'subject_id': sid, 'name': name, 'aliases': [n for n in bindings if n != name],
            'reading_aliases': [n for n in prior.get('reading_aliases', []) if n in bindings],
            'references': list(dict.fromkeys(u['reference'] for u in related.values())),
            'name_bindings': bindings, 'theme_bindings': [theme_units.binding(u) for u in related.values()]})
    return result


async def compile(llm, rows, previous, *, root, source_date='', force=False):
    all_units = [u for u in theme_units.units(rows) if u['subject_id'] in ('k', 'human')]
    indexed = {u['key']: u for u in all_units}
    cache = []
    if not force and (previous or {}).get('version') in {'cognition-brief-v23', VERSION}:
        for saved in previous.get('theme_cache', []):
            unit = indexed.get(saved['binding']['key'])
            if unit and saved['binding']['digest'] == unit['digest']:
                row = copy.deepcopy(saved)
                row.pop('names', None)
                row.pop('rejected_name_count', None)
                for p in row['points']:
                    p['references'] = [unit['reference']]
                cache.append(row)
    reused = {r['binding']['key'] for r in cache}
    changed = [u for u in all_units if u['key'] not in reused]
    rejected = 0
    pending_details = []
    if changed:
        numbers = {u['reference'] for u in changed}
        sources = [{k: r[k] for k in ('n', 'name', 'domain', 'body', 'subject_id', 'kind', 'basis')}
                   for r in rows if r['n'] in numbers]
        theme_rows = [{'n': n, **{k: u[k] for k in ('reference', 'section', 'body', 'domain', 'subject_id', 'kind', 'topics')}}
                      for n, u in enumerate(changed, 1)]
        binding = {'version': VERSION, 'themes': [theme_units.binding(u) for u in changed]}
        if force:
            from uuid import uuid4
            binding['explicit_generation'] = uuid4().hex
        prior_issues = {r['binding']['key']: r['pending'] for r in (previous or {}).get('pending_themes', [])}
        hints = [{'theme': n, **prior_issues[u['key']]} for n, u in enumerate(changed, 1) if u['key'] in prior_issues]
        payload = {'sources': sources, 'changed_themes': theme_rows, **({'prior_output_issues': hints} if hints else {})}
        returned = await run(CognitionPrompt(CONTRACT, payload,
            stage='brief_projection', source_date=source_date, preferred_thinking=False, shared_material_keys=('sources',)), llm,
            lambda raw: validate(raw, changed), binding=binding, checkpoint_date='', retry_syntax=False)
        generated = [r for r in returned if not r.get('pending')]
        rejected = sum(len(r.get('skipped_points', [])) for r in generated)
        errors = {r['binding']['key']: r['pending'] for r in returned if r.get('pending')}
        accepted_keys = {r['binding']['key'] for r in generated}
        pending_details = [{'binding': theme_units.binding(u), 'pending': errors.get(u['key'],
            {'code': 'theme_missing', 'message': '上次返回遗漏此主题，请完成本主题'})}
            for u in changed if u['key'] not in accepted_keys]
        cache.extend(generated)
    capsules, omissions = pack(cache)
    if any(o['point_count'] for o in omissions) and not any(c['points'] for c in capsules):
        raise books.BookError('本次简版认识均超出领域篇幅，保留上一版')
    data = {'version': VERSION, 'source_revision': '', 'source_date': source_date,
        'generated_at': datetime.now().astimezone().isoformat(), 'identities': identities(previous, rows, all_units),
        'capsules': capsules, 'theme_cache': cache, 'sources': theme_units.source_refs(rows),
        'rejected_point_count': rejected, 'budget_omissions': omissions,
        'budget_omitted_point_count': sum(r['point_count'] for r in omissions),
        'duplicate_omitted_point_count': 0, 'changed_theme_count': len(changed),
        'reused_theme_count': len(reused), 'pending_theme_count': len(all_units) - len(cache),
        'pending_themes': pending_details}
    return data
