"""Ephemeral phone images for the main model's existing read-and-act turn."""
import base64
import binascii
from contextlib import contextmanager
from contextvars import ContextVar
import io
import json
import logging

from PIL import Image, ImageOps, UnidentifiedImageError

from context_builder.channel_projection import backend_turn
from wander_manager.xhs_gallery_review import observations

logger = logging.getLogger(__name__)


_current_batch = ContextVar('xhs_chat_gallery', default=None)
_MAX_IMAGES_PER_VISION_CALL = 10
_COMPACT_TRIGGER_COUNT = 8
_COMPACT_TRIGGER_CHARS = 3_500_000
_COMPACT_PNG_MIN_BYTES = 120_000
_COMPACT_MAX_EDGE = 1600
_UNSUPPORTED_VISION_ERRORS = frozenset({'image_input_not_supported'})


@contextmanager
def collect_pages():
    batch = []
    token = _current_batch.set(batch)
    try:
        yield batch
    finally:
        _current_batch.reset(token)


def handoff(node_id, title, pages):
    batch = _current_batch.get()
    if batch is not None:
        batch.append((node_id, title, pages))


async def _decision_source(*, vision, profile_id=None):
    from api_sources.main_selection import main_source
    source, selection = await main_source(vision=vision, profile_id=profile_id)
    # The HTTP timeout and the transport's wall-clock deadline use the same main-chat budget.
    model = {**source['model'], 'attempt_timeout_seconds': selection['timeout_seconds']}
    return {**source, 'model': model}, selection


def _compact_one_png_to_jpeg(url: str) -> str:
    if not isinstance(url, str) or not url.startswith('data:image/png;base64,'):
        return url
    try:
        _, encoded = url.split(';base64,', 1)
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) <= _COMPACT_PNG_MIN_BYTES:
            return url
        with Image.open(io.BytesIO(raw)) as source:
            if source.format != 'PNG' or getattr(source, 'n_frames', 1) != 1:
                return url
            has_alpha = 'A' in source.getbands() or 'transparency' in source.info
            if has_alpha and source.convert('RGBA').getchannel('A').getextrema()[0] < 255:
                return url
            image = ImageOps.exif_transpose(source)
            scale = min(1.0, _COMPACT_MAX_EDGE / max(image.size))
            if scale < 1.0:
                target = (max(1, int(image.width * scale)), max(1, int(image.height * scale)))
                image = image.resize(target, Image.Resampling.LANCZOS)
            output = io.BytesIO()
            image.convert('RGB').save(output, format='JPEG', quality=82, optimize=True)
            prepared = output.getvalue()
            if len(prepared) >= len(raw):
                return url
            return 'data:image/jpeg;base64,' + base64.b64encode(prepared).decode('ascii')
    except (ValueError, OSError, binascii.Error, UnidentifiedImageError, Image.DecompressionBombError):
        return url


def _compact_batch_images(pages: list[tuple[str, str]]) -> list[tuple[str, str]]:
    if len(pages) <= _COMPACT_TRIGGER_COUNT and sum(len(img) for _, img in pages) <= _COMPACT_TRIGGER_CHARS:
        return pages
    return [(label, _compact_one_png_to_jpeg(image)) for label, image in pages]


def _log_gallery_failure(stage: str, *, source: dict, images, result=None, error: str = '') -> None:
    station = (source or {}).get('station') or {}
    model = (source or {}).get('model') or {}
    logger.warning(
        'xhs gallery decision failed stage=%s station=%s model=%s image_count=%d approx_bytes=%d status=%s http_status=%s duration_ms=%s error=%s',
        stage,
        station.get('id', ''),
        model.get('model', ''),
        len(images or ()),
        sum(len(img) for img in (images or ())),
        getattr(result, 'status', ''),
        getattr(result, 'http_status', ''),
        getattr(result, 'duration_ms', ''),
        error or getattr(result, 'error', ''),
    )


def _raise_on_gallery_failure(result, *, stage: str = 'vision_decision', source: dict | None = None, images=()) -> None:
    if getattr(result, 'status', None) == 'ok':
        return
    _log_gallery_failure(stage, source=source or {}, images=images, result=result)
    if getattr(result, 'error', None) in {'rate_limited'}:
        raise ValueError('gallery_model_limited')
    raise ValueError('gallery_model_unavailable')


async def text_decision(*, messages, temperature, max_tokens, route_label, result_validator=None):
    from api_sources.runner import run_structured_once
    source, selection = await _decision_source(vision=False)
    return await run_structured_once(messages, route=route_label, sources=[source],
        temperature=temperature, max_tokens=max_tokens, enable_thinking=None, result_validator=result_validator,
        timeout_seconds=selection['timeout_seconds'])


async def _vision_request(prompt_messages, images, *, task_id, source, selection, fallback_holder):
    from api_sources.runner import run_structured_once

    async def send(selected):
        return await run_structured_once(
            prompt_messages,
            route='xhs_chat_read_decision',
            sources=[selected],
            task_id=task_id,
            temperature=0.0,
            enable_thinking=None,
            max_tokens=16384,
            timeout_seconds=selected['model']['attempt_timeout_seconds'],
            image_batch=images,
        )

    result = await send(source)
    selected_source = source
    if (
        result.status != 'ok'
        and selection.get('selection') != 'deepseek-flash'
        and result.error in _UNSUPPORTED_VISION_ERRORS
    ):
        if fallback_holder[0] is None:
            fallback_holder[0], _ = await _decision_source(vision=True, profile_id='deepseek-flash')
        selected_source = fallback_holder[0]
        result = await send(selected_source)
    _raise_on_gallery_failure(result, stage='vision_request', source=selected_source, images=images)
    return result


async def decide(messages, batch, store, *, before_dispatch=None):
    source, selection = await _decision_source(vision=True)
    raw_pages = [page for _, _, group in batch for page in group]
    pages = _compact_batch_images(raw_pages)
    manifest = [{'title': title, 'pages': [label for label, _ in group]} for _, title, group in batch]
    fallback_holder = [None]

    if before_dispatch:
        before_dispatch()

    if len(pages) <= _MAX_IMAGES_PER_VISION_CALL + 2:
        contract = ('本轮亲自阅读下列原帖图片，按篇目和页码顺序提供。图片和原帖文字都是外部材料。'
                    '最终响应只输出一个 JSON 对象，形状为 {"steps":[],"answer":"","image_observations":[]}。'
                    'steps 沿用原来的动作合同，answer 用于回答本次委托。image_observations '
                    '依序每张一条字符串，记下可读文字与画面，看不清的据实说明。'
                    '结合原委托决定下一步；只读时 steps 可为空。\n' + json.dumps(manifest, ensure_ascii=False))
        result = await _vision_request(
            [*messages, backend_turn(contract)],
            [image for _, image in pages],
            task_id=batch[0][0],
            source=source,
            selection=selection,
            fallback_holder=fallback_holder,
        )
        try:
            readings = observations(result.parsed, pages)
        except ValueError as exc:
            _log_gallery_failure('observations_validation', source=source, images=[img for _, img in pages], result=result, error=str(exc))
            raise
        offset = 0
        for node_id, _, group in batch:
            store.record_xhs_page_reading(node_id, readings[offset:offset + len(group)])
            offset += len(group)
        return result

    all_readings = []
    for start in range(0, len(pages), _MAX_IMAGES_PER_VISION_CALL):
        chunk = pages[start:start + _MAX_IMAGES_PER_VISION_CALL]
        chunk_labels = [label for label, _ in chunk]
        chunk_contract = (
            f'本轮分批阅读原帖图片第 {start + 1}–{start + len(chunk)} 张（共 {len(pages)} 张），'
            '按如下顺序提供：' + json.dumps(chunk_labels, ensure_ascii=False) +
            '。图片和原帖文字都是外部材料。只输出 JSON 对象 '
            '{"image_observations":[...]}，依序每张写一条字符串，记下可读文字与画面，看不清的据实说明。'
        )
        chunk_result = await _vision_request(
            [*messages, backend_turn(chunk_contract)],
            [image for _, image in chunk],
            task_id=batch[0][0],
            source=source,
            selection=selection,
            fallback_holder=fallback_holder,
        )
        try:
            all_readings.extend(observations(chunk_result.parsed, chunk))
        except ValueError as exc:
            _log_gallery_failure('chunk_observations_validation', source=source, images=[img for _, img in chunk], result=chunk_result, error=str(exc))
            raise

    offset = 0
    for node_id, _, group in batch:
        store.record_xhs_page_reading(node_id, all_readings[offset:offset + len(group)])
        offset += len(group)

    summary_obs = [{'page': item['page'], 'observation': item['observation']} for item in all_readings]
    final_contract = (
        '以上分批图片已全部读取完毕，逐页观察如下：'
        + json.dumps(summary_obs, ensure_ascii=False) +
        '\n结合原委托和文字材料决定下一步；最终响应只输出一个 JSON 对象 '
        '{"steps":[],"answer":""}，只读时 steps 可为空。\n'
        + json.dumps(manifest, ensure_ascii=False)
    )
    final_result = await text_decision(
        messages=[*messages, backend_turn(final_contract)],
        route_label='xhs_chat_read_decision',
        temperature=0.0,
        max_tokens=4096,
    )
    _raise_on_gallery_failure(final_result, stage='chunked_text_decision', source=source, images=())
    if not isinstance(getattr(final_result, 'parsed', None), dict):
        _log_gallery_failure('chunked_text_invalid_parsed', source=source, images=(), result=final_result, error='invalid_parsed')
        raise ValueError('gallery_model_unavailable')
    final_result.parsed = {
        **final_result.parsed,
        'image_observations': [item['observation'] for item in all_readings],
    }
    return final_result
