"""Model-facing natural-language tool action protocol.

AI emits closed action blocks at the end of a response::

    @eyes 看看人类伙伴现在在做什么@

Blocks may span lines; the closing ``@`` may stand alone or end the last line.

The parser only recognizes registered tool names (including a unique prefix of
at least three characters).  A missing closing ``@`` is accepted solely for
the final non-empty line, which keeps tolerance local without turning ordinary
mentions into executable commands.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Iterable, Sequence


ACTION_FORMAT = "每个动作用 @工具名 完整自然语言动作@ 写成一个闭合块。纯文字回复把动作依次放在正文末尾，具体目标有标识时按原样带上。"

_CLOSE_DELIM = r"[@＠](?:[!！]?[\]】\)）])?"
_MULTILINE_CLOSE_RE = re.compile(_CLOSE_DELIM + r"$")
_STANDALONE_CLOSE_RE = re.compile(r"^" + _CLOSE_DELIM + r"$")
_CLOSED_ACTION_RE = re.compile(
    r"^\s*[@＠]\s*([A-Za-z][A-Za-z0-9_-]*)\s*(.*?)\s*" + _CLOSE_DELIM + r"\s*$"
)
_OPEN_ACTION_RE = re.compile(
    r"^\s*[@＠]\s*([A-Za-z][A-Za-z0-9_-]*)(?:\s+(.*?))?\s*$"
)
_CLOSE_ONLY_ACTION_RE = re.compile(
    r"^\s*([A-Za-z][A-Za-z0-9_-]*)(?:\s+(.*?))?\s*" + _CLOSE_DELIM + r"\s*$"
)
_EARLY_CLOSE_ACTION_RE = re.compile(
    r"^\s*[@＠]\s*([A-Za-z][A-Za-z0-9_-]*)\s*[@＠]\s+(.+?)\s*$"
)
_TRAILING_CLOSED_ACTION_RE = re.compile(
    r"[@＠]\s*([A-Za-z][A-Za-z0-9_-]*)\s*([^@＠\r\n]*?)\s*" + _CLOSE_DELIM + r"\s*$"
)
_SAME_LINE_ACTION_SPLIT_RE = re.compile(
    r"(" + _CLOSE_DELIM + r")\s*(?=[@＠]\s*([A-Za-z][A-Za-z0-9_-]*)(?:\s|" + _CLOSE_DELIM + r"))"
)
_LEGACY_LINE_RE = re.compile(
    r"^\s*(?:NATURAL[_\s]LANGUAGE\s*[:：]\s*)?"
    r"(?:TOOL_CALL\s*[:：]\s*.*|RESULTS_USED\s*[:：]\s*\[[^\n]*\])\s*$",
    re.IGNORECASE,
)
_RESULTS_USED_LINE_RE = re.compile(r"^\s*RESULTS_USED\s*[:：]\s*\[[^\n]*\]\s*$", re.IGNORECASE)
LEGACY_TOOL_CALL_HEADER_RE = re.compile(r"^ {0,3}TOOL_CALL[ \t]*(?:[:：](.*)|$)", re.IGNORECASE)


@dataclass(frozen=True)
class ToolActionDirective:
    tool: str
    instruction: str = ""
    closed: bool = True


@dataclass(frozen=True)
class _ActionSpan:
    directive: ToolActionDirective
    start: int
    end: int


def resolve_tool_name(name: str, known_tool_names: Iterable[str]) -> str | None:
    """Resolve an exact/case-insensitive name or one unique 3+ char prefix."""
    raw = str(name or "").strip()
    known = [str(item) for item in known_tool_names if str(item)]
    if raw in known:
        return raw
    case_matches = [item for item in known if item.lower() == raw.lower()]
    if len(case_matches) == 1:
        return case_matches[0]
    if len(raw) >= 3:
        prefix_matches = [item for item in known if item.lower().startswith(raw.lower())]
        if len(prefix_matches) == 1:
            return prefix_matches[0]
    return None



def _multiline_action_span(content, lines, offsets, closing, known):
    """Recognize a closed block without requiring a newline before its close."""
    last = lines[closing].rstrip("\r\n").rstrip()
    close_match = _MULTILINE_CLOSE_RE.search(last)
    if (not close_match or _CLOSED_ACTION_RE.match(last)
            or _EARLY_CLOSE_ACTION_RE.match(last)):
        return None
    for index in range(closing - 1, -1, -1):
        line = lines[index].rstrip("\r\n")
        if (bool(_STANDALONE_CLOSE_RE.fullmatch(line.strip())) or _CLOSED_ACTION_RE.match(line)
                or _EARLY_CLOSE_ACTION_RE.match(line)):
            break
        opening = _OPEN_ACTION_RE.match(line)
        if opening:
            name = opening.group(1)
            resolved = name if known is None else resolve_tool_name(name, known)
            if not resolved:
                return None
            start = (offsets[index] + opening.start(2) if opening.group(2) is not None
                     else offsets[index] + len(lines[index]))
            end = offsets[closing] + close_match.start()
            return index, _ActionSpan(
                ToolActionDirective(resolved, content[start:end].strip(), True),
                offsets[index], offsets[closing] + len(lines[closing]),
            )
        # Do not join a malformed block to a previous block's closing line.
        if _MULTILINE_CLOSE_RE.search(line.rstrip()):
            break
    return None


def _split_closed_line_spans(
    line: str,
    line_offset: int,
    line_total_len: int,
    resolve,
) -> tuple[bool, list[_ActionSpan]]:
    """Parse one or more closed @tool ...@ blocks on a single standalone line.

    Returns ``(saw_multi_boundary, spans)``. When multiple same-line blocks are
    syntactically present and any fails closed-block validation or tool
    resolution, fails closed by returning ``(True, [])``.
    """
    boundaries = [m.end(1) for m in _SAME_LINE_ACTION_SPLIT_RE.finditer(line)]
    if not boundaries:
        match = _CLOSED_ACTION_RE.match(line)
        if not match:
            return False, []
        resolved = resolve(match.group(1))
        if not resolved:
            return False, []
        return False, [
            _ActionSpan(
                ToolActionDirective(resolved, (match.group(2) or "").strip(), True),
                line_offset,
                line_offset + line_total_len,
            )
        ]

    starts = [0, *boundaries]
    ends = [*boundaries, len(line)]
    spans: list[_ActionSpan] = []
    last_idx = len(starts) - 1
    for i, (c_start, c_end) in enumerate(zip(starts, ends)):
        chunk = line[c_start:c_end]
        match = _CLOSED_ACTION_RE.match(chunk)
        if not match:
            return True, []
        resolved = resolve(match.group(1))
        if not resolved:
            return True, []
        span_end = line_offset + (line_total_len if i == last_idx else c_end)
        spans.append(
            _ActionSpan(
                ToolActionDirective(resolved, (match.group(2) or "").strip(), True),
                line_offset + c_start,
                span_end,
            )
        )
    return True, spans


def _parse_action_spans(
    content: str, known_tool_names: Iterable[str] | None,
) -> list[_ActionSpan]:
    """Read one trailing action batch, sharing source spans with cleanup.

    Only cleanup may omit a registry: syntactically closed standalone blocks
    can then be removed from persisted text without authorizing execution.
    """
    lines, offsets, multiline_blocks, literal_lines = _action_layout(content)
    if not lines:
        return []
    known = tuple(known_tool_names) if known_tool_names is not None else None
    def resolve(name: str) -> str | None:
        return name if known is None else resolve_tool_name(name, known)

    last_nonempty = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].strip()), -1)
    if last_nonempty < 0:
        return []

    found: list[_ActionSpan] = []
    index = last_nonempty
    while index >= 0:
        line = lines[index].rstrip("\r\n")
        if not line.strip():
            index -= 1
            continue
        if _RESULTS_USED_LINE_RE.fullmatch(line):
            index -= 1
            continue
        multiline = multiline_blocks.get(index)
        if multiline:
            opening_index, span = multiline
            resolved = resolve(span.directive.tool)
            if not resolved:
                break
            span = _ActionSpan(ToolActionDirective(resolved, span.directive.instruction, True),
                               span.start, span.end)
            found.append(span)
            index = opening_index - 1
            continue
        if index in literal_lines:
            break
        if _STANDALONE_CLOSE_RE.fullmatch(line.strip()):
            break

        # Retain the established "@eyes@ 看看现在" compatibility.
        early_close = _EARLY_CLOSE_ACTION_RE.match(line)
        if not early_close:
            saw_multi, line_spans = _split_closed_line_spans(line, offsets[index], len(lines[index]), resolve)
            if line_spans:
                found.extend(reversed(line_spans))
                index -= 1
                continue
            if saw_multi:
                break
        match = early_close
        closed = not bool(early_close)
        if not match and index == last_nonempty and known is not None:
            # Compatibility only: the final standalone line may omit exactly
            # one delimiter.  Registry resolution is mandatory in both cases.
            match = _CLOSE_ONLY_ACTION_RE.match(line) or _OPEN_ACTION_RE.match(line)
            closed = False
        if not match:
            remaining = line.rstrip()
            while known is not None and remaining:
                suffix = _TRAILING_CLOSED_ACTION_RE.search(remaining)
                if not suffix:
                    break
                resolved = resolve(suffix.group(1))
                if not resolved:
                    break
                found.append(_ActionSpan(
                    ToolActionDirective(resolved, (suffix.group(2) or "").strip(), True),
                    offsets[index] + suffix.start(), offsets[index] + len(remaining),
                ))
                remaining = remaining[:suffix.start()].rstrip()
            break
        resolved = resolve(match.group(1))
        if not resolved:
            break
        instruction = (match.group(2) or "").strip()
        found.append(_ActionSpan(
            ToolActionDirective(resolved, instruction, closed),
            offsets[index], offsets[index] + len(lines[index]),
        ))
        index -= 1
    found.reverse()
    return found


def extract_tool_actions(
    content: str,
    known_tool_names: Iterable[str],
) -> list[ToolActionDirective]:
    """Extract only registered actions from the trailing action batch."""
    return [span.directive for span in _parse_action_spans(str(content or ""), known_tool_names)]


def read_action_blocks(blocks, tools):
    """Read the same action syntax from dedicated JSON string slots, in order."""
    names = [name for name, tool in tools.items() if getattr(tool, 'visible_to_pro', True)]
    actions = []
    for block in blocks:
        if not isinstance(block, str):
            raise ValueError("工具动作需要写成一个闭合块")
        spans = _parse_action_spans(block.strip(), names)
        if len(spans) != 1 or spans[0].start != 0 or spans[0].end != len(block.strip()):
            raise ValueError("工具动作与本次可用工具不匹配")
        item = spans[0].directive
        actions.append({"tool": item.tool, "instruction": item.instruction})
    return actions


def _action_layout(content: str):
    """Locate closed blocks while keeping Markdown examples non-executable.

    A real outside opener owns its complete payload, so code/quotes *inside*
    an action do not change the interpretation of later action openers.
    """
    lines = content.splitlines(keepends=True)
    offsets, offset = [], 0
    for line in lines:
        offsets.append(offset)
        offset += len(line)
    candidates = {}
    for index in range(len(lines)):
        multiline = _multiline_action_span(content, lines, offsets, index, None)
        if multiline:
            candidates[index] = multiline
    openings = {opening: closing for closing, (opening, _) in candidates.items()}
    literal_lines, fence_char, fence_length = set(), '', 0
    index = 0
    while index < len(lines):
        line = lines[index].rstrip('\r\n')
        fence = re.match(r'^ {0,3}(`{3,}|~{3,})(.*)$', line)
        if fence_char:
            literal_lines.add(index)
            if (fence and fence[1][0] == fence_char and len(fence[1]) >= fence_length
                    and not fence[2].strip()):
                fence_char = ''
        elif line.startswith(('    ', '\t')) or line.lstrip(' ').startswith('>'):
            literal_lines.add(index)
        elif fence:
            literal_lines.add(index)
            fence_char, fence_length = fence[1][0], len(fence[1])
        elif index in openings:
            index = openings[index] + 1
            continue
        index += 1
    blocks = {closing: value for closing, value in candidates.items()
              if value[0] not in literal_lines}
    return lines, offsets, blocks, literal_lines


def closed_tool_action_ranges(content: str) -> list[tuple[int, int]]:
    """Source ranges of explicit multiline blocks; this never authorizes tools."""
    return [(span.start, span.end) for _, span in _action_layout(content)[2].values()]


def strip_tool_protocol_text(
    content: object,
    known_tool_names: Sequence[str] | None = None,
) -> str:
    """Remove model-only tool protocols from assistant-visible/history text."""
    text = str(content or "")
    # Remove the old paired block atomically before line processing; removing
    # only its tags would leave the JSON body available for later context.
    text = re.sub(
        r"\[TOOL_CALL\].*?\[/TOOL_CALL\]",
        "",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    known = tuple(known_tool_names or ())
    for span in reversed(_parse_action_spans(text, known or None)):
        text = text[:span.start] + text[span.end:]
    # Display cleanup also removes explicit closed blocks followed by prose.
    # Execution remains restricted to the registered trailing action batch.
    for start, end in reversed(closed_tool_action_ranges(text)):
        text = text[:start] + text[end:]
    lines = text.splitlines(keepends=True)
    cleaned: list[str] = []
    legacy_json_depth: int | None = None
    for index, line in enumerate(lines):
        if legacy_json_depth is not None:
            stripped = line.strip()
            if legacy_json_depth == 0 and not stripped.startswith("{"):
                legacy_json_depth = None
            else:
                legacy_json_depth += line.count("{") - line.count("}")
                if legacy_json_depth <= 0 and "}" in line:
                    legacy_json_depth = None
                continue
        if header := LEGACY_TOOL_CALL_HEADER_RE.match(line.rstrip('\r\n')):
            after = header[1] or ''
            depth = after.count("{") - after.count("}")
            legacy_json_depth = depth if (not after.strip() or depth > 0) else None
            continue
        if _LEGACY_LINE_RE.match(line):
            continue
        # Closed directives are safe to identify without a registry because
        # both delimiters and the standalone-line contract are present.
        if _CLOSED_ACTION_RE.match(line):
            continue
        cleaned.append(line)
    text = "".join(cleaned)
    text = re.sub(r"^ {0,3}NATURAL[_ \t]LANGUAGE[ \t]*[:：][ \t]*", "", text, flags=re.IGNORECASE | re.MULTILINE)
    try:
        bare = json.loads(text.strip())
        if isinstance(bare, dict) and bare.get("tool") and isinstance(bare.get("parameters"), dict):
            return ""
    except (TypeError, ValueError, json.JSONDecodeError):
        pass
    return text.strip("\r\n") if text.strip() else ""


__all__ = [
    "ACTION_FORMAT",
    "ToolActionDirective",
    "closed_tool_action_ranges",
    "extract_tool_actions",
    "read_action_blocks",
    "resolve_tool_name",
    "strip_tool_protocol_text",
]
