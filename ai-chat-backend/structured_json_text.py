"""Local JSON punctuation compatibility; preserve every string's text.

Only complete objects are accepted. This does not fill in fields, values or
closing brackets, and deliberately leaves ambiguous string boundaries alone.
"""
import json
import re


def parse_text_object(text):
    if not isinstance(text, str):
        return None
    text = text.strip()
    if not text.startswith('{') or not text.endswith('}'):
        return None
    out, stack = [], []
    previous = ''
    i = 0
    while i < len(text):
        char = text[i]
        if char == '"':
            key = bool(stack and stack[-1] == '{' and previous in ('{', ','))
            out.append(char)
            i += 1
            quotes = 0
            closed = False
            while i < len(text):
                char = text[i]
                if char == '\\':
                    out.append(text[i:i + 2])
                    i += 2
                    continue
                if char == '"':
                    next_pos = i + 1
                    while next_pos < len(text) and text[next_pos].isspace():
                        next_pos += 1
                    following = text[next_pos:next_pos + 1]
                    if key or following in (',', ']', '}'):
                        if quotes % 2:
                            return None
                        out.append(char)
                        i += 1
                        closed = True
                        break
                    # A literal paired quote inside prose, e.g. 说"今天"。
                    # Whitespace/JSON punctuation may instead indicate a
                    # missing separator or field: leave those cases unresolved.
                    adjacent = text[i + 1:i + 2]
                    if (not adjacent or adjacent.isspace() or text[i - 1].isspace()
                            or following in (':', '[', '{', '"', '\\')):
                        return None
                    out.append('\\"')
                    quotes += 1
                elif ord(char) < 32 and not key:
                    out.append(json.dumps(char)[1:-1])
                else:
                    out.append(char)
                i += 1
            if not closed:
                return None
            previous = '"'
            continue
        if char in '{[':
            stack.append(char)
        elif char in '}]':
            if not stack or stack.pop() != ('{' if char == '}' else '['):
                return None
        elif char == ',':
            following = text[i + 1:].lstrip()[:1]
            if following in ('}', ']') and previous not in ('', '{', '[', ',', ':'):
                i += 1
                continue
        out.append(char)
        if not char.isspace():
            previous = char
        i += 1
    normalized = ''.join(out)
    if normalized == text:
        return None

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate JSON key')
            result[key] = value
        return result

    try:
        result = json.loads(normalized, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        return None
    return result if isinstance(result, dict) else None


_FENCED_BLOCK = re.compile(r'[^{}`\[\]]*```(?:json)?[^\S\n]*\n?(.*?)```[^{}`\[\]]*', re.S | re.I)
_TRAILING_EOI = re.compile(r'<EOI>(\s*}?)\s*$')


def _strip_trailing_eoi(text):
    return _TRAILING_EOI.sub(r'\1', text, count=1)


def _decode_json_value(text, *, allow_missing_summary_bracket=False):
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        if re.fullmatch(r'<EOI>\s*}?', text[exc.pos:]):
            value = json.loads(text[:exc.pos] + text[exc.pos + len('<EOI>'):])
        elif (allow_missing_summary_bracket and exc.msg == "Expecting ',' delimiter"
              and re.fullmatch(r'\}\s*\]\s*\}\s*', text[exc.pos:])):
            value = json.loads(text[:exc.pos] + ']' + text[exc.pos:])
            rows = value.get('summaries') if isinstance(value, dict) else None
            if (not isinstance(rows, list) or not rows or not isinstance(rows[-1], dict)
                    or next(reversed(rows[-1]), None) != 'points'
                    or not isinstance(rows[-1]['points'], list)):
                raise
        else:
            raise
    if isinstance(value, str):
        value = json.loads(value)
    return value


def extract_json_object(
    raw,
    *,
    allow_list_key=None,
    allow_empty_list_key=None,
    allow_leading_prose=True,
    allow_trailing_prose=True,
    reject_trailing_json_chars=True,
    allow_missing_summary_bracket=False,
):
    """Extract one JSON object from text or structured data without inventing content."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, list):
        if allow_list_key is not None:
            return {allow_list_key: raw}
        if raw == [] and allow_empty_list_key is not None:
            return {allow_empty_list_key: []}
        raise json.JSONDecodeError('Expected a JSON object', '', 0)
    if not isinstance(raw, str):
        raise json.JSONDecodeError('Expected a JSON string or object', '', 0)
    text = raw.strip().lstrip('\ufeff').strip()
    if not text:
        raise json.JSONDecodeError('Empty JSON text', text, 0)
    if '```' in text:
        block = _FENCED_BLOCK.fullmatch(text)
        if not block:
            raise json.JSONDecodeError('Ambiguous fenced JSON payload', text, 0)
        text = block[1].strip()
    value = None
    try:
        value = _decode_json_value(text, allow_missing_summary_bracket=allow_missing_summary_bracket)
    except json.JSONDecodeError as first_exc:
        stripped = _strip_trailing_eoi(text)
        repaired = parse_text_object(stripped) if stripped.startswith('{') and stripped.endswith('}') else None
        if repaired is not None:
            value = repaired
        else:
            start = re.match(r'[^{}\[\]"]*', text).end() if allow_leading_prose else 0
            candidate = text[start:]
            if not candidate or (not allow_leading_prose and not candidate.startswith(('{', '['))):
                raise first_exc
            if start > 0:
                try:
                    value = _decode_json_value(candidate, allow_missing_summary_bracket=allow_missing_summary_bracket)
                except json.JSONDecodeError:
                    stripped_cand = _strip_trailing_eoi(candidate)
                    if stripped_cand.startswith('{') and stripped_cand.endswith('}'):
                        value = parse_text_object(stripped_cand)
            if value is None:
                try:
                    decoded, end = json.JSONDecoder().raw_decode(candidate)
                except json.JSONDecodeError:
                    raise first_exc from None
                tail = candidate[end:]
                if tail.strip():
                    if not allow_trailing_prose:
                        raise first_exc
                    if reject_trailing_json_chars and re.search(r'[{}\[\]"]', tail):
                        raise first_exc
                    if tail.lstrip().startswith(('{', '[')):
                        raise first_exc
                if isinstance(decoded, str):
                    decoded = json.loads(decoded)
                value = decoded
    if isinstance(value, dict):
        return value
    if isinstance(value, list):
        if allow_list_key is not None:
            return {allow_list_key: value}
        if value == [] and allow_empty_list_key is not None:
            return {allow_empty_list_key: []}
    raise json.JSONDecodeError('Expected a JSON object', text, 0)
