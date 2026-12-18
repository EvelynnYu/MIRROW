"""Address existing sections of a frozen page without quoting its prose."""
import re
from collections import Counter

from .books import BookError


_HEADING = re.compile(r'^[ ]{0,3}(#{1,6})[ \t]+(.+?)\s*$')
_FENCE = re.compile(r'^[ ]{0,3}(`{3,}|~{3,})')


def _blocks(body):
    """Locate real headings and blank lines, including around fenced examples."""
    headings, breaks = [], []
    fence = ''
    offset = 0
    for line in body.splitlines(keepends=True):
        end = offset + len(line)
        marker = _FENCE.match(line)
        if fence:
            if marker and marker[1].startswith(fence) and not line[marker.end():].strip():
                fence = ''
        elif marker:
            fence = marker[1]
        elif heading := _HEADING.match(line):
            headings.append((heading[2].strip(), len(heading[1]), offset, end))
        elif not line.strip():
            breaks.append((offset, end))
        offset = end
    return headings, breaks


def _section_entries(body):
    headings, breaks = _blocks(body)
    if headings:
        boundaries = [('开篇', 1, 0, 0), *headings]
    else:
        boundaries = [('', 0, 0, 0), *(('', 0, start, end) for start, end in breaks)]
    spans = []
    for (title, level, head_start, end), stop in zip(
        boundaries, [b[2] for b in boundaries[1:]] + [len(body)]
    ):
        fragment = body[end:stop]
        if fragment.strip():
            start = end + len(fragment) - len(fragment.lstrip())
            spans.append((title, level, head_start, start, end + len(fragment.rstrip())))
    if not headings:
        if len(spans) < 2:
            return {}
        return {
            f'第{i}段 · {body[a:b].splitlines()[0][:12].rstrip()}': (0, a, a, b)
            for i, (_, _, _, a, b) in enumerate(spans, 1)
        }
    counts = Counter(title for title, _, _, _ in headings)
    if body[:headings[0][2]].strip():
        counts['开篇'] += 1
    return {
        title: (level, head_start, a, b)
        for title, level, head_start, a, b in spans
        if counts[title] == 1
    }


def sections(body):
    return {title: (a, b) for title, (_, _, a, b) in _section_entries(body).items()}


def extend_draft(body, section, addition):
    """A later paragraph proposal may repeat the draft from that paragraph onward."""
    label = re.fullmatch(r'第(\d+)段\s*·\s*(.+)', section.strip()) if isinstance(section, str) else None
    if not label:
        return None
    for index, (level, _, start, end) in enumerate(_section_entries(body).values(), 1):
        if level or str(index) != label[1] or not body[start:end].startswith(label[2]):
            continue
        tail = body[start:]
        if addition == tail or addition.startswith(tail + '\n\n'):
            return body[:start] + addition
    return None


def replacement(body, section, new_text):
    from . import books
    section = section.strip() if isinstance(section, str) else ''
    entries = _section_entries(body)
    meta = entries.get(section)
    matched_title = section
    if meta is None and section:
        wanted = books.title_key(section)
        matches = [(k, v) for k, v in entries.items() if books.title_key(k) == wanted]
        if len(matches) == 1:
            matched_title, meta = matches[0]
    if meta is None:
        raise BookError('所选小节在本次书页中无法唯一定位')
    level, head_start, body_start, body_end = meta
    text = new_text.strip()
    if not text:
        raise BookError('小节修订需要该节的正文；其他小节请另列')
    all_headings, _ = _blocks(text)
    first, _, rest = text.partition('\n')
    heading = _HEADING.match(first)
    if heading and level > 0:
        first_level, first_title = len(heading[1]), heading[2].strip()
        if first_title == matched_title or books.title_key(first_title) == books.title_key(matched_title):
            content = rest.strip()
            if not content or any(h_lvl <= level for _, h_lvl, _, _ in _blocks(content)[0]):
                raise BookError('小节修订需要该节的正文；其他小节请另列')
            return body_start, body_end, content
        if first_level <= level:
            existing_titles = {title for title, _, _, _ in _blocks(body)[0]}
            if (not rest.strip() or first_title in existing_titles
                    or any(h_lvl <= level for _, h_lvl, _, _ in _blocks(rest)[0])):
                raise BookError('小节修订需要该节的正文；其他小节请另列')
            if matched_title == '开篇':
                return body_start, body_end, text
            return head_start, body_end, text
    if level > 0 and any(h_lvl <= level for _, h_lvl, _, _ in all_headings):
        raise BookError('小节修订需要该节的正文；其他小节请另列')
    return body_start, body_end, text
