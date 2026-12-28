"""Main-brain direct HTML crafting tool for live chat."""
from __future__ import annotations

import asyncio
import re
from typing import Any, Dict, Optional

from .base_tool import BaseTool, ToolResult, ToolStatus
from .execution_context import emit_tool_progress, get_request_identity, get_request_user_message

_TITLE_HINT_RE = re.compile(r'《([^》\r\n]{1,80})》')


async def _recent_dialogue_excerpt(session_id: str, fallback_user_text: str) -> str:
    if session_id:
        try:
            from event_chronicle import get_global_chronicle
            rows = await asyncio.to_thread(
                get_global_chronicle().get_messages_by_session_id,
                session_id,
                12,
                desc=True,
            )
            lines = []
            for row in rows or []:
                role = row.get('role')
                if role not in ('user', 'assistant'):
                    continue
                if row.get('event_type'):
                    continue
                content = str(row.get('content') or '').strip()
                if not content:
                    continue
                speaker = '人类伙伴' if role == 'user' else 'AI'
                lines.append(f'{speaker}：{content[:320]}')
            if lines:
                return '\n'.join(lines[-8:])
        except Exception:
            pass
    text = str(fallback_user_text or '').strip()
    return f'人类伙伴：{text[:600]}' if text else ''


class CraftHtmlTool(BaseTool):
    """Let AI's active main brain directly craft interactive HTML gifts in chat."""

    name = 'craft_html'
    single_use = True
    single_use_success_only = True
    max_calls_per_round = 1
    description = (
        '由当前主大脑直接编写可互动单文件 HTML 作品，在沙箱实测无报错后直接以礼物卡片形式附在聊天消息下并收入工作坊作品柜。'
    )
    flash_description = '由当前主大脑直接编写可互动单文件 HTML 作品并作为礼物卡片发到聊天，同时收入小机工作坊作品柜'
    pro_guide = (
        '你想亲手给人类伙伴做一个可直接打开玩耍或收藏的互动 HTML 作品时，调用此工具并写清标题、玩法/交互机制、'
        '视觉风格与想放进去的细节（Canvas 小游戏、像素宠物、拟物掌机/小票/唱片机、涂鸦刮刮乐、'
        'Web Audio 音效玩具、支持自动存档的养成或图鉴等都可以自由发挥）。工具会由你当前主大脑直接编写完整网页，'
        '在沙箱实测无报错后直接作为礼物卡片发到聊天并收进工作坊作品柜；需要改动大工程时仍可用工作坊协作。'
    )
    parameters_schema = {
        'type': 'object',
        'properties': {
            'title': {'type': 'string', 'description': '可选，作品标题'},
            'brief': {'type': 'string', 'description': '创意、玩法、视觉风格、细节与想送出的心意'},
            'summary': {'type': 'string', 'description': '可选，作品简短说明'},
            'gift_note': {'type': 'string', 'description': '可选，附在礼物上的简短赠言'},
        },
        'required': ['brief'],
    }

    def compile_action_text(self, instruction: str) -> Optional[Dict[str, Any]]:
        text = str(instruction or '').strip()
        if not text:
            return {'brief': '结合刚才的对话语境，亲手做一个有创意又好看的小互动 HTML 礼物送给人类伙伴'}
        params: Dict[str, Any] = {'brief': text}
        match = _TITLE_HINT_RE.search(text)
        if match:
            title = match.group(1).strip()
            if title:
                params['title'] = title
        return params

    def get_user_facing_description(self, **kwargs) -> str:
        title = str(kwargs.get('title') or '').strip()
        return f'正在亲手制作《{title}》' if title else '正在亲手编写互动小作品'

    async def execute(self, **kwargs) -> ToolResult:
        brief = str(kwargs.get('brief') or '').strip()
        title = str(kwargs.get('title') or '').strip()
        summary = str(kwargs.get('summary') or '').strip()
        gift_note = str(kwargs.get('gift_note') or '').strip()
        if not brief:
            brief = title
        if not brief:
            return ToolResult(status=ToolStatus.ERROR, content='', error='缺少作品创意说明 brief')

        session_id, _, _ = get_request_identity()
        user_text = get_request_user_message()
        recent_dialogue = await _recent_dialogue_excerpt(session_id, user_text)

        try:
            from workshop.main_brain_craft import craft_and_publish
            from workshop.service import get_service

            result = await craft_and_publish(
                get_service(),
                title=title,
                brief=brief,
                summary=summary,
                gift_note=gift_note,
                visibility='public',
                session_id=session_id,
                recent_dialogue=recent_dialogue,
                progress_cb=emit_tool_progress,
            )
        except Exception as exc:
            return ToolResult(status=ToolStatus.ERROR, content='', error=f'互动作品制作失败：{exc}')

        artifact = result['artifact']
        card = result['card']
        display_title = (card or {}).get('title') or title or artifact['name']
        storage_note = '已接入独立存档（storage.v1）' if result.get('supports_storage') else '单次离线交互'
        check_info = result.get('checks') or {}
        check_note = check_info.get('note') or (
            '沙箱页面加载通过' + ('（自动修复 1 次）' if result.get('repaired') else '')
        )
        return ToolResult(
            status=ToolStatus.SUCCESS,
            content=(
                f'已由主大脑亲手完成《{display_title}》（{artifact["name"]}，{storage_note}），'
                f'{check_note}；成品卡片已附在本条回复下方并收入工作坊作品柜。'
            ),
            extra_data={
                'workshop': card,
                'job_id': result['job_id'],
                'artifact_id': artifact['id'],
                'checks': check_info,
                'supports_storage': bool(result.get('supports_storage')),
            },
        )
