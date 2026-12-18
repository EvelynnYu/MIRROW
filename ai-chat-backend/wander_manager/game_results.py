"""Read-only game results from provider receipts, separate from AI's feelings."""
from __future__ import annotations

import json
import re
from typing import Any

from .cedartoy_sim_games import GUIDES

# CedarToy screens append their whole save state as a compact JSON blob after the
# player-facing line (garden/delve etc.), and test results repeat account/slot
# bookkeeping. Human-facing projections keep the prose only; the raw payload
# stays authoritative in the node record.
_JSON_BLOB_MIN = 40
_MODE_MARKER = re.compile(r"\s*·\s*(?:short_fast|full_fast|快速版|标准版)模式")
_ACCOUNT_LINE = re.compile(r"^\s*存档身份[:：].*$", re.M)
_ACCOUNT_NOTE = re.compile(r"[（(]账号档案永久保留[^）)]*[）)]")
_JSON_TAIL = re.compile(r'[\[{]\s*"')


def _json_end(text: str, start: int) -> int | None:
    stack: list[str] = []
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            stack.append("}" if char == "{" else "]")
        elif char in "}]":
            if not stack or stack[-1] != char:
                return None
            stack.pop()
            if not stack:
                return index + 1
    return None


def _strip_json_blocks(text: str) -> str:
    pieces: list[str] = []
    cursor = 0
    index = 0
    while index < len(text):
        if text[index] in "{[":
            end = _json_end(text, index)
            if end is not None and end - index >= _JSON_BLOB_MIN:
                block = text[index:end]
                try:
                    json.loads(block)
                except (ValueError, TypeError):
                    pass
                else:
                    pieces.append(text[cursor:index])
                    cursor = index = end
                    continue
        index += 1
    pieces.append(text[cursor:])
    return "".join(pieces)


def human_text(value: Any) -> str:
    """Player-facing prose only: no save-state dumps, account ids or mode flags."""
    text = str(value or "")
    if not text:
        return ""
    text = text.split("[STATE]", 1)[0]
    text = _strip_json_blocks(text)
    text = _MODE_MARKER.sub("", text)
    text = _ACCOUNT_NOTE.sub("", text)
    text = _ACCOUNT_LINE.sub("", text)
    lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            if lines and lines[-1] != "":
                lines.append("")
            continue
        if stripped[0] in "{[":
            try:
                json.loads(stripped)
            except (ValueError, TypeError):
                pass
            else:
                continue
        # A stored summary may have cut a state dump mid-object, so its braces
        # never balance. Drop everything from the first JSON-looking tail.
        tail = _JSON_TAIL.search(line)
        if tail is not None:
            line = line[:tail.start()].rstrip()
            if not line:
                continue
        lines.append(line.rstrip())
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines).strip()


def completed(payload: dict[str, Any]) -> bool:
    from .game_handler import _completion
    return payload.get('game_complete') is True or any(
        _completion(str(payload.get('game') or ''), value)
        for key in ('checkpoint', 'outcome')
        if isinstance(value := payload.get(key), dict))


def _endings(state):
    values = state.get('all_endings') or [state.get('ending')]
    result = []
    for value in values if isinstance(values, list) else []:
        if isinstance(value, str) and value.strip():
            item = {'title': value.strip(), 'narrative': ''}
        elif isinstance(value, dict):
            item = {key: value.get(key) if isinstance(value.get(key), str) else ''
                    for key in ('title', 'narrative')}
        else:
            continue
        if any(item.values()) and item not in result:
            result.append(item)
    return result


def result_fact(payload: dict[str, Any]) -> dict[str, Any] | None:
    game = payload.get('game')
    checkpoint = payload.get('checkpoint') or {}
    checkpoint = checkpoint if isinstance(checkpoint, dict) else {}
    base = {key: payload.get(key) for key in ('game', 'game_name', 'slot', 'playthrough_key')}
    complete = completed(payload)
    if game in {'mbti', 'sins_virtues'}:
        if not complete or payload.get('test_restart_pending') is True:
            return None
        text = checkpoint.get('text')
        if isinstance(text, str) and text.strip():
            return {**base, 'kind': 'test_result', 'complete': True,
                    'text': text, 'source_field': 'checkpoint'}
    elif game == 'detroit':
        # A completed campaign's scene intentionally clears its ending. Its
        # terminal chapter record retains every protagonist's ending.
        card = checkpoint.get('record_card') or {}
        chapters = card.get('chapters') if isinstance(card, dict) else None
        if complete and isinstance(chapters, list) and chapters:
            last = chapters[-1]
            if isinstance(last, dict) and (endings := _endings(last)):
                return {**base, 'kind': 'campaign_ending', 'complete': True,
                        'chapter': last.get('chapter_number'), 'endings': endings,
                        'source_field': 'checkpoint.record_card.chapters[-1]'}
        sources = ('outcome', 'checkpoint') if payload.get('action') == 'start_next_chapter' else ('outcome', 'checkpoint', 'before')
        for source in sources:
            state = payload.get(source)
            if isinstance(state, dict) and (endings := _endings(state)):
                chapter = state.get('chapter') or {}
                return {**base, 'kind': 'campaign_ending' if complete else 'chapter_ending',
                        'complete': complete, 'chapter': chapter.get('number') if isinstance(chapter, dict) else None,
                        'endings': endings, 'source_field': source}
    elif game == 'moonlit' and complete:
        from .game_handler import _moonlit_state
        outcome = payload.get('outcome') or {}
        text = outcome.get('text') if isinstance(outcome, dict) else ''
        text = text or checkpoint.get('text') or ''
        return {**base, 'kind': 'run_result', 'complete': True,
                'text': str(text).split('[STATE]', 1)[0].strip(),
                'phase': _moonlit_state(checkpoint).get('phase') or '', 'source_field': 'outcome/checkpoint'}
    elif (game == 'fishing' and payload.get('action') == 'cmd') or game in GUIDES:
        outcome = payload.get('outcome') or {}
        text = outcome.get('text') if isinstance(outcome, dict) else ''
        if isinstance(text, str) and text.strip():
            return {**base, 'kind': 'fishing_result' if game == 'fishing' else 'action_result', 'complete': False,
                    'text': text, 'source_field': 'outcome'}
    return None


def human_fact(fact):
    """The reading copy of a result fact; the raw payload stays authoritative."""
    if not isinstance(fact, dict):
        return fact
    value = dict(fact)
    if 'text' in value:
        value['text'] = human_text(value.get('text'))
    endings = value.get('endings')
    if isinstance(endings, list):
        value['endings'] = [
            {**item, 'title': human_text(item.get('title')),
             'narrative': human_text(item.get('narrative'))}
            if isinstance(item, dict) else item
            for item in endings
        ]
    return value


def key_results(results):
    """Keep the decisive outcomes; earlier one-step receipts are already narrated.

    Test results, run/campaign endings are kept; for ongoing action games only
    the latest step result survives the reading projection. Raw steps remain in
    the game record.
    """
    values = [item for item in (results or []) if isinstance(item, dict)]
    decisive = [item for item in values
                if str(item.get('kind') or '') not in {'action_result', 'fishing_result'}]
    steps = [item for item in values
             if str(item.get('kind') or '') in {'action_result', 'fishing_result'}]
    return decisive + steps[-1:]


def result_facts(nodes):
    results = []
    for node in nodes:
        payload = node.get('source_payload') or {}
        if node.get('execution_status') != 'succeeded' or not isinstance(payload, dict):
            continue
        fact = result_fact(payload)
        if fact:
            if any(all(previous.get(key) == fact.get(key) for key in (
                    'game', 'playthrough_key', 'kind', 'chapter', 'text', 'endings')) for previous in results):
                continue
            results.append({**fact, 'source_node_id': str(node.get('node_id') or ''),
                            'at': str(node.get('completed_at') or '')})
    return results


def result_text(fact, *, titles_only=False):
    if not fact:
        return ''
    labels = {'test_result': '测试结果', 'campaign_ending': '本周目终章结局',
              'chapter_ending': '章节结局', 'run_result': '本局结果', 'fishing_result': '钓鱼行动结果',
              'action_result': '这一步的结果'}
    label = labels.get(fact.get('kind'), '游戏结果')
    text = human_text(fact.get('text'))
    if fact.get('endings'):
        text = '\n'.join('：'.join(part for part in (
            human_text(ending.get('title')),
            '' if titles_only else human_text(ending.get('narrative'))) if part)
            for ending in fact['endings'])
    if fact.get('phase'):
        phase = human_text(fact['phase'])
        text = (phase + '\n' + text).strip() if phase else text
    name = fact.get('game_name') or fact.get('game') or '游戏'
    return f"{name} · {label}：\n{text}".strip() if text else f"{name} · {label}"


_REVIEW_DROP = {'record_card', 'progress_receipt', 'revision', 'node_id', 'chapter_id',
                'save_id', 'seed'}


def _humanize(value):
    if isinstance(value, dict):
        return {str(key): _humanize(item) for key, item in value.items()
                if str(key) not in _REVIEW_DROP}
    if isinstance(value, list):
        return [_humanize(item) for item in value]
    if isinstance(value, str):
        return human_text(value)
    return value


def review_material(payload):
    # The record card repeats earlier chapters and a save-state JSON blob is not
    # reading material. Current screen, action, checkpoint and the confirmed
    # result remain; the raw payload stays authoritative in the node record.
    view = _humanize(payload)
    if fact := result_fact(payload):
        view['confirmed_result'] = human_fact(fact)
    return view
