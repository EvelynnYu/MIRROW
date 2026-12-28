"""Pure protocol-library checks; no action executor or live scheduler."""
import sys
import unittest
from pathlib import Path

_BACKEND = str(Path(__file__).resolve().parents[1])
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from tool_action_protocol import extract_tool_actions, strip_tool_protocol_text


class ToolProtocolLayoutTests(unittest.TestCase):
    def test_markdown_action_examples_never_execute(self):
        from visible_reply import clean_visible_reply
        for sample in ('    @send_voice\n    场景@', '\t@send_voice 场景@',
                       '> @send_voice 场景@', '```\n@send_voice\n场景@',
                       '```\n@send_voice\n场景@\n```', '`@send_voice 场景@`'):
            with self.subTest(sample=sample):
                self.assertEqual(extract_tool_actions(sample, ('send_voice',)), [])
                self.assertEqual(clean_visible_reply(sample), sample)
        raw = '@send_voice\n```\n场景@\n@timer\n动作@'
        self.assertEqual([a.tool for a in extract_tool_actions(raw, ('send_voice', 'timer'))],
                         ['send_voice', 'timer'])

    def test_indented_body_survives_protocol_stripping(self):
        text = "    [💭] 字面代码"
        self.assertEqual(strip_tool_protocol_text(text), text)
        self.assertEqual(strip_tool_protocol_text(text + '\nTOOL_CALL: {"tool":"eyes","parameters":{}}'), text)

    def test_closed_action_and_legacy_json_do_not_leak(self):
        self.assertEqual(strip_tool_protocol_text('正文\n@eyes 看看@\nTOOL_CALL:\n{"tool":"eyes","parameters":{}}'), "正文")
        self.assertEqual(strip_tool_protocol_text('[TOOL_CALL]{"tool":"eyes"}[/TOOL_CALL]'), "")

    def test_extraction_still_requires_registered_tail(self):
        self.assertEqual(extract_tool_actions("正文\n@unknown 看看@", ("eyes",)), [])
        self.assertEqual(extract_tool_actions("正文里提到 @eyes 看看", ("eyes",)), [])
        result = extract_tool_actions("正文\n@eyes 看看@", ("eyes",))
        self.assertEqual([(item.tool, item.instruction) for item in result], [("eyes", "看看")])

    def test_multiline_last_line_closing_and_literal_body_are_shared(self):
        for tool in ('send_voice', 'timer'):
            for delimiter in ('@', '＠'):
                for newline in ('\n', '\r\n'):
                    instruction = '第一段，保留 user@example.test。' + newline + '第二段。'
                    block = delimiter + tool + newline + newline + instruction + delimiter
                    text = '正文。' + newline + block
                    actions = extract_tool_actions(text, (tool,))
                    self.assertEqual([(a.tool, a.instruction, a.closed) for a in actions],
                                     [(tool, instruction, True)])
                    self.assertEqual(strip_tool_protocol_text(text), '正文。')
                    self.assertEqual(extract_tool_actions(text, ()), [])
                    self.assertEqual(extract_tool_actions(text + newline + '后续正文。', (tool,)), [])
                    self.assertEqual(strip_tool_protocol_text(text + newline + '后续正文。'),
                                     '正文。' + newline + '后续正文。')

    def test_multiline_blocks_do_not_merge_neighboring_actions(self):
        raw = '正文\n@send_voice\n第一句@\n@timer\n指令二@'
        actions = extract_tool_actions(raw, ('send_voice', 'timer'))
        self.assertEqual([(a.tool, a.instruction) for a in actions],
                         [('send_voice', '第一句'), ('timer', '指令二')])
        self.assertEqual(strip_tool_protocol_text(raw), '正文')
        self.assertEqual(extract_tool_actions('@eyes 看看@\n没有开头@', ('eyes',)), [])

    def test_same_line_multiple_closed_actions_split_and_fail_closed(self):
        tools = ('deep_recall', 'bookshelf', 'check_phone', 'eyes')

        same_tool = '正文\n@deep_recall 查整天 2026-06-05@ @deep_recall 查整天 2026-06-12@ @deep_recall 查整天 2026-06-27@'
        self.assertEqual(
            [(a.tool, a.instruction, a.closed) for a in extract_tool_actions(same_tool, tools)],
            [
                ('deep_recall', '查整天 2026-06-05', True),
                ('deep_recall', '查整天 2026-06-12', True),
                ('deep_recall', '查整天 2026-06-27', True),
            ],
        )
        self.assertEqual(strip_tool_protocol_text(same_tool, tools), '正文')
        self.assertEqual(strip_tool_protocol_text(same_tool), '正文')

        mixed = '@deep_recall 查摘要 人类伙伴 人设@ @bookshelf 查看近期收藏@'
        self.assertEqual(
            [(a.tool, a.instruction) for a in extract_tool_actions(mixed, tools)],
            [('deep_recall', '查摘要 人类伙伴 人设'), ('bookshelf', '查看近期收藏')],
        )
        self.assertEqual(strip_tool_protocol_text('回复\n' + mixed, tools), '回复')

        adjacent = '@check_phone@@eyes 看看@'
        self.assertEqual(
            [(a.tool, a.instruction) for a in extract_tool_actions(adjacent, tools)],
            [('check_phone', ''), ('eyes', '看看')],
        )

        with_email = '@eyes 给 user@example.test 留言@'
        self.assertEqual(
            [(a.tool, a.instruction) for a in extract_tool_actions(with_email, tools)],
            [('eyes', '给 user@example.test 留言')],
        )

        bad_tail = '@deep_recall 查整天 2026-06-05@ @not_a_tool 瞎写@'
        self.assertEqual(extract_tool_actions(bad_tail, tools), [])


if __name__ == "__main__":
    unittest.main()
