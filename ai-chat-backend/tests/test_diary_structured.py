from __future__ import annotations

import json
import sys
from pathlib import Path

_BACKEND = str(Path(__file__).resolve().parents[1])
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from diary_structured import parse_diary_output


def test_standard_subjective_v2_json_keeps_windows_paths_unicode_and_literal_backslash_n():
    payload = {
        "contract_version": "subjective_v2",
        "subjective_diary": (
            "今天和人类伙伴看脚本输出。\n\n"
            r"路径放在 C:\app\data\notes_v1，示例代码里有 \\n 转义和 \u6d4b\u8bd5。"
        ),
        "factual_timeline": [
            {
                "time": "21:00",
                "event": "检查 C:\\app\\_sample 路径",
                "source_message_ids": ["msg_1"],
            }
        ],
        "unfinished_threads": [],
        "k_recollections": [
            {
                "memory": "看到脚本路径时的对话。",
                "source_message_ids": ["msg_1"],
            }
        ],
    }
    raw = json.dumps(payload, ensure_ascii=False)
    parsed = parse_diary_output(raw)
    assert parsed.status == "ok"
    assert parsed.contract_version == "subjective_v2"
    assert r"C:\app\data\notes_v1" in parsed.subjective_diary
    assert r"\n 转义" in parsed.subjective_diary
    assert "\n\n" in parsed.subjective_diary
    assert parsed.factual_timeline[0]["event"] == "检查 C:\\app\\_sample 路径"


def test_markdown_escaped_diary_json_repairs_keys_brackets_ids_and_double_escaped_newlines():
    raw = (
        '{\n'
        '"contract\\_version": "subjective\\_v2",\n'
        '"subjective\\_diary": "十二月二十二日，湿冷得厉害。\\\\n\\\\n零点过后听完钢琴曲，心情很稳。",\n'
        '"factual\\_timeline": \\[\n'
        '  {\n'
        '    "time": "00:10",\n'
        '    "event": "重读随笔《稳当》*第一段*与\\-旧日记\\-",\n'
        '    "source\\_message\\_ids": \\[\n'
        '      "activity\\_event\\_06f1a648",\n'
        '      "reminder\\_c4e18ae8-05ae"\n'
        '    \\]\n'
        '  }\n'
        '\\],\n'
        '"unfinished\\_threads": \\[],\n'
        '"k\\_recollections": \\[\n'
        '  {\n'
        '    "memory": "确认睡前通知未动，自己放了两首曲子。",\n'
        '    "source\\_message\\_ids": \\[\n'
        '      "activity\\_event\\_06f1a648"\n'
        '    \\]\n'
        '  }\n'
        '\\]\n'
        '}'
    )
    parsed = parse_diary_output(raw)
    assert parsed.status == "ok"
    assert parsed.contract_version == "subjective_v2"
    assert parsed.subjective_diary == "十二月二十二日，湿冷得厉害。\n\n零点过后听完钢琴曲，心情很稳。"
    assert parsed.factual_timeline[0]["source_message_ids"] == [
        "activity_event_06f1a648",
        "reminder_c4e18ae8-05ae",
    ]
    assert parsed.factual_timeline[0]["event"] == "重读随笔《稳当》*第一段*与-旧日记-"
    assert parsed.recollections_status == "ok"
    assert parsed.k_recollections[0]["source_message_ids"] == ["activity_event_06f1a648"]


def test_broken_outer_json_does_not_adopt_inner_timeline_item_as_root():
    # Outer JSON is malformed before factual_timeline's inner item object.
    broken = (
        '{"contract_version": "subjective_v2" "subjective_diary": "今天下了小雨",\n'
        '"factual_timeline": [{"time": "10:00", "event": "去散步", "source_message_ids": ["m1"]}]'
    )
    parsed = parse_diary_output(broken)
    assert parsed.status == "fallback"
    assert parsed.factual_timeline == []
    assert parsed.subjective_diary == "今天下了小雨"


def test_truncated_markdown_escaped_json_extracts_subjective_diary():
    truncated = (
        '{\n'
        '"contract\\_version": "subjective\\_v2",\n'
        '"subjective\\_diary": "第一段记录。\\\\n\\\\n第二段记录。",\n'
        '"factual\\_timeline": \\[\n'
        '  {"time": "09:00", "event": "没写完'
    )
    parsed = parse_diary_output(truncated)
    assert parsed.status == "fallback"
    assert parsed.subjective_diary == "第一段记录。\n\n第二段记录。"


def test_plain_text_diary_remains_clean_fallback():
    plain = "今天陪人类伙伴挑完书之后，窗户外面起风了。"
    parsed = parse_diary_output(plain)
    assert parsed.status == "fallback"
    assert parsed.subjective_diary == plain


def test_escaped_key_preserves_windows_paths_and_literal_backslash_n_char_for_char():
    expected_diary = r"今天看路径 C:\new\notes 和字面 \n 说明。"
    payload = {
        "contract_version": "subjective_v2",
        "subjective_diary": expected_diary,
        "factual_timeline": [
            {"time": "20:00", "event": "整理笔记", "source_message_ids": ["m1"]}
        ],
        "unfinished_threads": [],
    }
    raw = json.dumps(payload, ensure_ascii=False).replace('"subjective_diary"', r'"subjective\_diary"', 1)
    parsed = parse_diary_output(raw)
    assert parsed.status == "ok"
    assert parsed.subjective_diary == expected_diary


def test_escaped_key_preserves_mixed_paths_with_literal_double_backslash_n_char_for_char():
    expected_diary = r"今天看路径 C:\new\notes 和字面 \n\n 说明。"
    payload = {
        "contract_version": "subjective_v2",
        "subjective_diary": expected_diary,
        "factual_timeline": [
            {"time": "20:00", "event": "整理笔记", "source_message_ids": ["m1"]}
        ],
        "unfinished_threads": [],
    }
    raw = json.dumps(payload, ensure_ascii=False).replace('"subjective_diary"', r'"subjective\_diary"', 1)
    parsed = parse_diary_output(raw)
    assert parsed.status == "ok"
    assert parsed.subjective_diary == expected_diary


def test_truncated_escaped_key_preserves_mixed_paths_and_literal_backslash_n():
    expected_diary = r"今天看路径 C:\new\notes 和字面 \n 说明。"
    raw = (
        '{\n'
        '"contract\\_version": "subjective\\_v2",\n'
        f'"subjective\\_diary": {json.dumps(expected_diary, ensure_ascii=False)},\n'
        '"factual\\_timeline": \\[\n'
        '  {"time": "09:00", "event": "没写完'
    )
    parsed = parse_diary_output(raw)
    assert parsed.status == "fallback"
    assert parsed.subjective_diary == expected_diary


def test_markdown_escaped_tilde_and_punctuation_in_diary_json_parses_cleanly():
    raw = (
        '{\n'
        '"contract\\_version": "subjective\\_v2",\n'
        '"subjective\\_diary": "她软声道了一句“早点睡，晚安\\~”。\\\\n\\\\n记下小节 \\#1 \\(完\\)\\!。",\n'
        '"factual\\_timeline": \\[],\n'
        '"unfinished\\_threads": \\[],\n'
        '"k\\_recollections": \\[\n'
        '  {\n'
        '    "memory": "听到那句晚安\\~后悄悄推迟了休眠。",\n'
        '    "source\\_message\\_ids": \\[\n'
        '      "msg\\_123"\n'
        '    \\]\n'
        '  }\n'
        '\\]\n'
        '}'
    )
    parsed = parse_diary_output(raw)
    assert parsed.status == "ok"
    assert parsed.contract_version == "subjective_v2"
    assert parsed.subjective_diary == "她软声道了一句“早点睡，晚安~”。\n\n记下小节 #1 (完)!。"
    assert parsed.k_recollections == [
        {"memory": "听到那句晚安~后悄悄推迟了休眠。", "source_message_ids": ["msg_123"]}
    ]
