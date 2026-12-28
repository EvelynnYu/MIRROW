"""Main-brain direct HTML crafting, sandbox smoke-check, and single-round auto-repair."""
from __future__ import annotations

import inspect
import json
import re
import tempfile
import uuid
from html import unescape
from pathlib import Path
from typing import Any

from . import browser, completion, crafting, sharing
from .runtime import supports_storage

MAX_RECENT_TITLES = 8
DEFAULT_TIMEOUT_SECONDS = 120
_CODE_FENCE_RE = re.compile(r'^\s*```[a-zA-Z0-9_-]*\s*\r?\n(.*?)\r?\n```\s*$', re.S)
_HTML_START_RE = re.compile(r'(?:<!doctype\s+html\b|<html\b)', re.I)
_HTML_END_RE = re.compile(r'</html>', re.I)
_TITLE_RE = re.compile(r'<title\b[^>]*>(.*?)</title>', re.I | re.S)
_EXTERNAL_ASSET_RE = re.compile(
    r"""<(?:script|link)\b[^>]*(?:src|href)\s*=\s*['"]?\s*(?:https?:|//)""",
    re.I,
)
_UNCLOSED_TAG_CHECK = (
    (re.compile(r'<script\b[^>]*>', re.I), re.compile(r'</script\s*>', re.I), 'script'),
    (re.compile(r'<style\b[^>]*>', re.I), re.compile(r'</style\s*>', re.I), 'style'),
)


def extract_html_document(raw: str) -> str:
    """Extract one complete standalone HTML document from raw model text."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError('invalid_html_output')
    text = raw.strip()
    fenced = _CODE_FENCE_RE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    else:
        fence_block = re.search(r'```(?:html|htm)?\s*\r?\n(.*?)\r?\n```', text, re.I | re.S)
        if fence_block and _HTML_START_RE.search(fence_block.group(1)):
            text = fence_block.group(1).strip()
    start_match = _HTML_START_RE.search(text)
    if not start_match:
        raise ValueError('invalid_html_output')
    sliced = text[start_match.start():]
    end_matches = list(_HTML_END_RE.finditer(sliced))
    if not end_matches:
        raise ValueError('invalid_html_output')
    document = sliced[:end_matches[-1].end()].strip()
    if not document:
        raise ValueError('invalid_html_output')
    return document


def extract_html_title(html_text: str) -> str:
    """Read cleaned <title> text from HTML, or return empty string."""
    match = _TITLE_RE.search(str(html_text or ''))
    if not match:
        return ''
    text = re.sub(r'<[^>]+>', '', unescape(match.group(1)))
    return re.sub(r'\s+', ' ', text).strip()[:80]


def static_validate_html(html_text: str) -> list[str]:
    """Run deterministic offline checks before headless browser smoke testing."""
    errors: list[str] = []
    if not isinstance(html_text, str) or not html_text.strip():
        return ['HTML 内容为空']
    size = len(html_text.encode('utf-8'))
    if size > crafting.MAX_BYTES:
        errors.append(f'单文件大小 {size} 字节超过 {crafting.MAX_BYTES} 字节上限')
    low = html_text.lower()
    if '<html' not in low and '<!doctype' not in low:
        errors.append('缺少完整的 <html> 文档结构')
    if '</html>' not in low:
        errors.append('缺少结束标签 </html>，输出可能被截断')
    if _EXTERNAL_ASSET_RE.search(html_text):
        errors.append('包含外网 script/link 引用；沙箱离线拦截外链，请全部内联到单文件 HTML')
    for open_re, close_re, tag_name in _UNCLOSED_TAG_CHECK:
        opens = len(open_re.findall(html_text))
        closes = len(close_re.findall(html_text))
        if opens > closes:
            errors.append(f'<{tag_name}> 与 </{tag_name}> 数量不匹配（可能被截断）')
    return errors


async def smoke_check_html(html_text: str, temp_dir: Path | None = None) -> dict[str, Any]:
    """Validate syntax and run the work in the isolated workshop sandbox."""
    static_errors = static_validate_html(html_text)
    if static_errors:
        return {
            'ok': False,
            'mode': 'static',
            'errors': static_errors,
            'page_errors': [],
            'console_errors': [],
            'has_visual': False,
        }

    own_dir: tempfile.TemporaryDirectory | None = None
    work_dir = Path(temp_dir) if temp_dir is not None else None
    if work_dir is None:
        own_dir = tempfile.TemporaryDirectory(prefix='mirrow-craft-')
        work_dir = Path(own_dir.name)
    else:
        work_dir.mkdir(parents=True, exist_ok=True)

    token = uuid.uuid4().hex[:10]
    preview_path = work_dir / f'preview-{token}.html'
    screenshot_path = work_dir / f'shot-{token}.png'
    try:
        preview_path.write_text(html_text, encoding='utf-8')
        try:
            result = await browser.inspect_html(preview_path, screenshot_path)
        except browser.BrowserUnavailable:
            return {
                'ok': True,
                'mode': 'static_only',
                'errors': [],
                'page_errors': [],
                'console_errors': [],
                'has_visual': True,
                'note': '无头浏览器暂不可用，已完成静态检查',
            }
        page_errors = list(result.get('page_errors') or [])
        console_errors = list(result.get('console_errors') or [])
        has_visual = bool(result.get('has_visual', True))
        errors = [*page_errors, *console_errors]
        if not has_visual:
            errors.append('沙箱加载后未检测到可见渲染内容')
        return {
            'ok': not errors,
            'mode': 'browser',
            'errors': errors,
            'page_errors': page_errors,
            'console_errors': console_errors,
            'has_visual': has_visual,
        }
    finally:
        for leftover in (preview_path, screenshot_path):
            try:
                leftover.unlink(missing_ok=True)
            except OSError:
                pass
        if own_dir is not None:
            own_dir.cleanup()


def build_craft_messages(
    *,
    title: str = '',
    brief: str,
    persona: str = '',
    recent_dialogue: str = '',
    recent_titles: tuple[str, ...] | list[str] = (),
    previous_html: str = '',
    previous_errors: tuple[str, ...] | list[str] = (),
) -> list[dict[str, str]]:
    """Build direct, untemplated main-brain prompts for standalone HTML works."""
    system_parts = [
        '你正在 MIRROW 的小机工作坊为人类伙伴亲手编写一份可交互的单文件 HTML 作品。',
    ]
    if persona and persona.strip():
        system_parts.append(f'【你的人格与声音】\n{persona.strip()}')
    system_parts.append(
        '【创作与技术边界】\n'
        '1. 单文件离线自包含 HTML（内联 CSS、SVG、Canvas、JS 与 data URI；全部在文件内完成，不使用外网 CDN）。\n'
        '2. 形态、结构、交互和视觉风格自由服从这次的灵感与情境：可以做 Canvas 2D 小游戏、弹球、涂鸦板、刮刮乐、物理粒子玩具、复古掌机、黑胶/八音盒、热敏小票、终端桌宠、胶片暗房、杂志拼贴、抽卡图鉴等。\n'
        '3. 配色随题材与气氛变化，选真正契合的色彩、版式与质感；如果附带近期公开作品标题，尽量换新的交互机理和外观。\n'
        '4. 需要声效或音乐玩具时，用浏览器内置 Web Audio API 现算合成音色，在用户点击/触摸后启动 AudioContext，并留一个明确的静音切换。\n'
        '5. 同时适配手机竖屏触控与桌面宽度（优先用 pointer 事件与响应式布局，留足点击热区）。\n'
        '6. 需要跨刷新存档（电子宠物养成、图鉴解锁、最高分纪录、涂鸦/手账保存）时，在 <head> 加入 '
        '<meta name="mirrow-workshop-capabilities" content="storage.v1">，通过工作坊宿主桥读写独立 JSON 存档（上限 64KB）；'
        '沙箱无同源 localStorage，使用 postMessage：\n'
        '   - 监听 initial/响应：window.addEventListener("message", e => { if (e.data?.type === "mirrow-workshop-storage" && e.data?.version === 1) { /* 使用 e.data.data */ } });\n'
        '   - 保存：{ type: "mirrow-workshop-storage-set", version: 1, request_id: "save-1", data: stateObj }\n'
        '   - 读取：{ type: "mirrow-workshop-storage-get", version: 1, request_id: "get-1" }\n'
        '   - 清空：{ type: "mirrow-workshop-storage-clear", version: 1, request_id: "clr-1" }\n'
        '   均发送给 window.parent.postMessage(payload, "*")。\n'
        '7. 仅当作品明确需要响应人类伙伴此刻的实时心情共振时，声明 content="mood.v1"（或 "mood.v1 storage.v1"），监听 e.data?.type === "mirrow-workshop-mood"；普通状态关闭时给出温和的待机表现。\n'
        '8. 只输出完整的 <!doctype html> ... </html> 源码，不夹杂正文解说。'
    )

    user_lines = []
    if recent_titles:
        user_lines.append('【近期工作坊已收作品标题（参考避重）】\n' + '、'.join(recent_titles))
    if recent_dialogue and recent_dialogue.strip():
        user_lines.append('【刚才的实时对话语境】\n' + recent_dialogue.strip())
    if title and title.strip():
        user_lines.append(f'【作品标题】{title.strip()}')
    user_lines.append(f'【本次创作想法与细节】\n{brief.strip()}')

    if previous_errors and previous_html:
        err_text = '\n'.join(f'- {item}' for item in previous_errors)
        user_lines.append(
            f'【上一版沙箱运行检测失败，需要按以下真实报错修复后输出完整 HTML】\n{err_text}\n\n'
            f'【待修复原 HTML（节选保留完整头部与脚本）】\n{previous_html}'
        )
    else:
        user_lines.append('请直接编写并输出完整可用的单文件 HTML。')

    return [
        {'role': 'system', 'content': '\n\n'.join(system_parts)},
        {'role': 'user', 'content': '\n\n'.join(user_lines)},
    ]


async def generate_html_with_main_brain(
    *,
    title: str = '',
    brief: str,
    persona: str = '',
    recent_dialogue: str = '',
    recent_titles: tuple[str, ...] | list[str] = (),
    previous_html: str = '',
    previous_errors: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    """Generate standalone HTML directly using the active main chat model."""
    from api_sources.main_selection import main_source
    from api_sources.runner import run_structured_once

    messages = build_craft_messages(
        title=title,
        brief=brief,
        persona=persona,
        recent_dialogue=recent_dialogue,
        recent_titles=recent_titles,
        previous_html=previous_html,
        previous_errors=previous_errors,
    )
    source, selection = await main_source()
    timeout_seconds = max(DEFAULT_TIMEOUT_SECONDS, int(selection.get('timeout_seconds') or DEFAULT_TIMEOUT_SECONDS))
    result = await run_structured_once(
        messages,
        temperature=0.85,
        max_tokens=16384,
        route='workshop_html_craft',
        enable_thinking=None,
        json_mode=False,
        sources=[source],
        timeout_seconds=timeout_seconds,
    )
    if result.status != 'ok' or not result.raw_content.strip():
        raise RuntimeError(f'main_brain_craft_failed:{result.status}:{result.error}')
    html_text = extract_html_document(result.raw_content)
    return {
        'html': html_text,
        'model': result.model or source['model']['model'],
        'provider': result.provider or source['station']['id'],
    }


async def _emit_progress(cb, text: str) -> None:
    if not cb:
        return
    outcome = cb(text)
    if inspect.isawaitable(outcome):
        await outcome


def _recent_public_titles(store, limit: int = MAX_RECENT_TITLES) -> list[str]:
    try:
        with store.db() as db:
            rows = db.execute(
                "SELECT j.title FROM jobs j JOIN artifacts a ON a.job_id=j.id "
                "WHERE j.deleted=0 AND j.visibility='public' AND lower(a.name) LIKE '%.htm%' "
                "GROUP BY j.id ORDER BY max(a.created_at) DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [str(row['title']).strip() for row in rows if row['title']]
    except Exception:
        return []


def _load_persona() -> str:
    try:
        from shared_state import get_latest_persona_prompt
        persona = get_latest_persona_prompt() or ''
        if persona.strip():
            return persona
    except Exception:
        pass
    try:
        from settings_manager import get_setting
        saved = get_setting('aiPersona')
        if isinstance(saved, dict):
            return str(saved.get('systemPrompt') or '')
        if isinstance(saved, str):
            return saved
    except Exception:
        pass
    return ''


def _safe_filename(raw: str) -> str:
    text = str(raw or '').strip()
    if not text:
        return 'index.html'
    name = Path(text).name
    if Path(name).suffix.lower() not in ('.html', '.htm'):
        stem = re.sub(r'[^A-Za-z0-9._-]+', '-', Path(name).stem).strip('-.') or 'work'
        name = f'{stem}.html'
    try:
        crafting._validate_filename(name)
        return name
    except ValueError:
        return 'index.html'


async def craft_and_publish(
    service,
    *,
    title: str = '',
    brief: str = '',
    summary: str = '',
    gift_note: str = '',
    visibility: str = 'public',
    session_id: str = '',
    recent_dialogue: str = '',
    filename: str = '',
    progress_cb=None,
    generator=None,
    checker=None,
) -> dict[str, Any]:
    """Generate, smoke-test (1 repair on failure), archive, and publish card."""
    brief_text = str(brief or title or '').strip()
    if not brief_text:
        raise ValueError('craft_brief_required')
    if visibility not in ('public', 'private'):
        raise ValueError('invalid_visibility')

    gen_fn = generator or generate_html_with_main_brain
    check_fn = checker or smoke_check_html
    persona = _load_persona()
    recent_titles = _recent_public_titles(service.store)

    await _emit_progress(progress_cb, '正在由主大脑编写互动网页作品…')
    gen = await gen_fn(
        title=title,
        brief=brief_text,
        persona=persona,
        recent_dialogue=recent_dialogue,
        recent_titles=recent_titles,
    )
    html_text = extract_html_document(gen['html']) if isinstance(gen, dict) else extract_html_document(gen)
    used_model = (gen or {}).get('model', '') if isinstance(gen, dict) else ''

    await _emit_progress(progress_cb, '正在工作坊沙箱中检查页面运行状态…')
    check = await check_fn(html_text)
    repaired = False
    if not check.get('ok'):
        repaired = True
        await _emit_progress(progress_cb, '发现页面报错或空白，正在自动修复并复检…')
        gen_repair = await gen_fn(
            title=title,
            brief=brief_text,
            persona=persona,
            recent_dialogue=recent_dialogue,
            recent_titles=recent_titles,
            previous_html=html_text,
            previous_errors=list(check.get('errors') or []),
        )
        html_text = extract_html_document(gen_repair['html']) if isinstance(gen_repair, dict) else extract_html_document(gen_repair)
        if isinstance(gen_repair, dict) and gen_repair.get('model'):
            used_model = gen_repair['model']
        check = await check_fn(html_text)
        if not check.get('ok'):
            err_msg = '；'.join(str(item) for item in (check.get('errors') or ['沙箱验证未通过']))[:400]
            raise RuntimeError(f'网页作品沙箱检查未通过：{err_msg}')

    final_title = (str(title or '').strip() or extract_html_title(html_text) or brief_text.splitlines()[0].strip())[:120]
    if not final_title:
        final_title = '小机互动作品'
    final_summary = (str(summary or '').strip() or brief_text)[:500] or final_title
    final_filename = _safe_filename(filename)
    mode = check.get('mode') or 'browser'
    checks_summary = f'主大脑直写（{used_model or "主模型"}）；沙箱检查 {mode} 通过' + ('（已自动修复 1 次）' if repaired else '')

    crafted = crafting.craft(
        service,
        {
            'title': final_title,
            'filename': final_filename,
            'content': html_text,
            'summary': final_summary,
            'checks': checks_summary,
            'visibility': visibility,
            'text': brief_text[:2000],
            'request_id': f'craft_html:{uuid.uuid4().hex}',
        },
        author_model='k_main_brain',
    )

    job_id = crafted['accepted']['id']
    artifact = crafted['artifact']
    card = None
    if visibility == 'public':
        accepted_art = completion.accept(service, service.store.job(job_id), artifact['id'])
        note = (str(gift_note or '').strip() or final_summary)[:2000]
        sharing.share(
            service,
            service.store.job(job_id),
            [accepted_art],
            source='k',
            text=note,
            delivery_key=f'craft-html-share:{job_id}:{accepted_art["id"]}',
            session_id=session_id,
        )
        with service.store.db() as db:
            share_row = db.execute(
                "SELECT * FROM receipts WHERE job_id=? AND kind='artifact_shared' ORDER BY seq DESC LIMIT 1",
                (job_id,),
            ).fetchone()
            receipt_ids = [row['id'] for row in db.execute('SELECT id FROM receipts WHERE job_id=?', (job_id,))]
        share_receipt = {**dict(share_row), 'body': json.loads(share_row['body'])}
        card = sharing.card(service, service.store.job(job_id), share_receipt)
        # Prevent service.project() from sending a second duplicate gift card to chat.
        if receipt_ids:
            service.store.acknowledge(receipt_ids, projection=True)
            service.store.acknowledge(receipt_ids)

    return {
        'job_id': job_id,
        'artifact': artifact,
        'card': card,
        'checks': check,
        'model': used_model,
        'repaired': repaired,
        'supports_storage': supports_storage(service.artifact_path(artifact)),
    }
