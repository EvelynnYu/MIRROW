"""Review complete book changes against the frozen material before publishing."""
import json
import re

from . import books, digestion_changes
from .output_repair import ContractError, parse


def _read(raw):
    content = raw.get('content') if isinstance(raw, dict) else raw
    if not isinstance(content, str) and not (isinstance(raw, dict) and 'content' not in raw):
        raise books.BookError('认知返回缺少可读取的正文')
    try:
        value = parse(raw, empty_array_key='changes')
    except (ValueError, TypeError):
        text = content.strip() if isinstance(content, str) else ''
        start = re.match(r'^(?:```(?:json)?\s*)?\{\s*"changes"\s*:\s*\[\s*', text)
        if not start:
            if text and not text.startswith(('{', '[', '```')):
                raise ContractError('book_no_changes_object', '模型返回了普通文字，未交词条。') from None
            raise
        # Only walk the top-level array from its known start. Never scan for
        # braces in prose or complete an unfinished string/object ourselves.
        decoder = json.JSONDecoder()
        pos, rows = start.end(), []
        while True:
            try:
                row, end = decoder.raw_decode(text, pos)
            except ValueError:
                if not rows or (text[pos:] and not text[pos:].startswith('{')):
                    raise
                return rows, [{'index': len(rows) + 1, 'reason': '从此条起返回中断或无法解析'}]
            rows.append(row)
            tail = re.match(r'\s*,\s*', text[end:])
            if tail:
                pos = end + tail.end()
            elif text[end:].strip() in ('', ']'):
                return rows, [{'reason': '返回缺少结尾，后续条目未确认'}]
            else:
                raise ValueError('invalid changes array')
    changes = value.get('changes')
    if not isinstance(changes, list):
        raise books.BookError('认知返回需要 changes 列表')
    if isinstance(raw, dict) and raw.get('finish_reason') == 'length':
        return changes, [{'reason': '输出达到长度上限，后续条目未确认'}]
    return changes, []


def review(raw, domain, material):
    rows, pending = _read(raw)
    notes = []

    def prepare(changes, notes):
        return digestion_changes.prepare({'changes': changes}, domain, material, first_page_notes=notes)

    try:
        plans = prepare(rows, notes)
    except books.BookError:
        pass
    else:
        if not pending:
            return plans, notes, [], 0
        # A valid batch may contain coordinated renames on the same page.
        # Keep its jointly validated plans even when the next entry was cut.
        skipped = {note['change'] for note in notes}
        accepted = 0
        for index, row in enumerate(rows, 1):
            if index in skipped:
                continue
            try:
                effective = bool(prepare([row], []))
            except books.BookError:
                effective = True  # This edit needs its jointly validated peers.
            accepted += effective
        return plans, notes, pending, accepted if plans else 0

    # A malformed entry can't invalidate an unrelated page. Changes which
    # touch the same page or destination title still undergo joint validation.
    groups = []
    owners = {}
    notes = []
    rows = list(rows)
    extensions = digestion_changes.fold_draft_extensions(rows, domain, material)
    folded = set(extensions.values())
    for index, row in enumerate(rows, 1):
        if index in folded:
            continue
        indices = [index, extensions[index]] if index in extensions else [index]
        skipped = []
        try:
            single = prepare([row], skipped)
        except books.BookError as exc:
            pending.extend({'index': i, 'reason': str(exc)} for i in indices)
            continue
        notes.extend({**note, 'change': index} for note in skipped)
        if not single:
            continue
        norm_row = digestion_changes.normalize_change(row, domain, material)
        targets = norm_row.get('targets', [])
        for target in targets if isinstance(targets, list) else [targets]:
            canon = (digestion_changes.canonical_target_key(target, domain, material['target_map'])
                     if material.get('target_mode') == 'named'
                     else digestion_changes.target_key(target, domain))
            owners.setdefault(canon, []).append(index)
        keys = {('title', books.title_key(p['data']['name'])) for p in single}
        keys.update(('entry', e['entry_id']) for p in single for e in p['before'])
        for prior_keys, prior_indices in list(groups):
            if keys & prior_keys:
                groups.remove((prior_keys, prior_indices))
                keys.update(prior_keys)
                indices.extend(prior_indices)
        groups.append((keys, sorted(indices)))

    conflicts = set()
    for target, indices in owners.items():
        if len(indices) < 2:
            continue
        combined, blocked = digestion_changes.combine_local_edits({i: rows[i - 1] for i in indices}, domain, material, target)
        conflicts.update(blocked)
        if combined:
            kept = [i for i in indices if i not in blocked]
            rows[kept[0] - 1] = combined
            folded.update(kept[1:])

    plans, accepted = [], 0
    for _, indices in sorted(groups, key=lambda group: group[1][0]):
        pending.extend({'index': i, 'reason': '同一主题被重复改写'} for i in indices if i in conflicts)
        indices = [i for i in indices if i not in conflicts]
        writers = [i for i in indices if i not in folded]
        if not writers:
            continue
        group_notes = []
        try:
            group_plans = prepare([rows[i - 1] for i in writers], group_notes)
        except books.BookError as exc:
            pending.extend({'index': i, 'reason': str(exc)} for i in indices)
        else:
            plans.extend(group_plans)
            notes.extend({**note, 'change': writers[note['change'] - 1]} for note in group_notes)
            if group_plans:
                accepted += len(indices) - len(group_notes)
    return plans, notes, sorted(pending, key=lambda issue: issue.get('index', len(rows) + 1)), accepted
