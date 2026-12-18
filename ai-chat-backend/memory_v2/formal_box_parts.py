"""Lossless text locators for day-end ownership; these are not memory boxes."""
import re
from hashlib import sha256


VERSION = 'source-parts-v1'


def canonical_part(value, *, source=None):
    """Resolve alternate spellings of the same address, without inferring a source."""
    if not isinstance(value, str):
        return value
    match = re.fullmatch(r'(?:s)?([1-9]\d*):(?:p)?([1-9]\d*)', value)
    if match:
        return f's{match[1]}:p{match[2]}'
    if source and re.fullmatch(r'p[1-9]\d*', value):
        return f'{source}:{value}'
    return value


def parts(ref, content):
    # Punctuation only supplies stable addresses. The model sees the complete
    # message and decides which addresses describe each affair.
    pieces = re.findall(r'.*?(?:[，,。！？!?；;\r\n]+[”’」』）)]*|$)', content, re.DOTALL)
    pieces = [piece for piece in pieces if piece] or ['']
    return [{'ref': f'{ref}:p{i}', 'text': text} for i, text in enumerate(pieces, 1)]


def locations(ref, content):
    result, start = {}, 0
    for part in parts(ref, content):
        end = start + len(part['text'])
        result[part['ref']] = {'span_start': start, 'span_end': end,
            'span_digest': sha256(part['text'].encode('utf8')).hexdigest()}
        start = end
    return result


def owns_record(content, owned_spans, record):
    """Whole-source legacy receipts or exactly bound new occurrence material."""
    span = record.get('source_span')
    if span:
        start, end = span['span_start'], span['span_end']
        if (not 0 <= start < end <= len(content)
                or sha256(content[start:end].encode('utf8')).hexdigest() != span['span_digest']):
            return False
    else:
        start, end = 0, len(content)
    cursor = start
    for part in sorted(owned_spans, key=lambda p: p['span_start']):
        if part['span_start'] > cursor:
            break
        cursor = max(cursor, part['span_end'])
        if cursor >= end:
            return True
    return False
