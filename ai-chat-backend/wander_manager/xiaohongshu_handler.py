"""Single dedicated-device XHS material producer for chat and Wander."""
from __future__ import annotations
import asyncio
import inspect
import re
from datetime import datetime
from .event_handlers import BaseEventHandler
from .xiaohongshu_adb import AdbXiaohongshuSource
from .xhs_request import compile_task, validate_task

class BrowseXiaohongshuHandler(BaseEventHandler):
    def __init__(self, *, device_source=None):
        super().__init__(None)
        self._device_source = device_source or AdbXiaohongshuSource()

    async def handle(self, event):
        payload = await self.fetch_one_post(activity_reason=str(event.details.get('reason') or '首页推荐'))
        event.details.update(payload)
        event.description = '刷小红书'
        event.process_log = '小红书读取：' + str(payload.get('status'))
        return event

    async def fetch_one_post(self, *, exclude_ids=None, exclude_content_keys=None,
                             activity_reason='', task=None, cursor=None, frames_out=None):
        task = validate_task(task) if task else await compile_task(activity_reason or '浏览首页推荐')
        if task['operation'] == 'continue':
            return {'status': 'resume_requires_runtime'}
        try:
            call_kwargs = {'task': task, 'cursor': cursor or {}, 'exclude_ids': set(exclude_ids or ())}
            params = inspect.signature(self._device_source.fetch_task).parameters
            if 'exclude_content_keys' in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            ):
                call_kwargs['exclude_content_keys'] = set(exclude_content_keys or ())
            raw = await self._device_source.fetch_task(**call_kwargs)
        except Exception as exc:
            return {'status': 'device_error', 'error': type(exc).__name__}
        if not isinstance(raw, dict):
            return {'status': 'invalid_device_result'}
        result = dict(raw)
        frames = result.pop('frames', [])
        screenshot = result.pop('screenshot_base64', '')
        result.update(source_provider='xiaohongshu_android_adb',
                      execution_mode='dedicated_device_direct', material_version=1,
                      task_spec=task, retrieved_at=datetime.now().isoformat())
        if result.get('status') != 'success':
            return result
        capture = result.get('gallery_capture') or {}
        if not frames and screenshot and not capture.get('declared_total'):
            frames = [{'label': 'visible_screen', 'screenshot_base64': screenshot}]
        if capture.get('declared_total'):
            frames = [frame for frame in frames if frame.get('page') in capture.get('captured_pages', [])]
        video_reading = result.get('video_reading')
        has_video_material = bool(isinstance(video_reading, dict) and video_reading.get('has_material'))
        if (not frames and not has_video_material) or not result.get('source_id'):
            return dict(result, status='insufficient_device_evidence')
        from .xhs_gallery_review import prepare_pages
        pages = await asyncio.to_thread(prepare_pages, frames) if frames else []
        if frames_out is not None and pages:
            frames_out.extend(pages)
        ui_text = str(result.pop('ui_text', '') or '')
        result.update(content_summary=result.get('content_summary') or result.get('article_text') or result.get('title', ''),
            evidence_excerpt=re.sub(r"\s+", " ", ui_text).strip()[:240], source_ui_text=ui_text[:3000],
            gallery_labels=[label for label, _ in pages], image_observations=[],
            media_observation=('native_screens_for_review' if pages else 'video_text_summary_for_review'))
        result.setdefault('coverage', {'text':'visible_excerpt','images':'visible_screen','video':'not_played'})
        result['coverage'] = {**result['coverage'], 'image_analysis': 'pending' if pages else 'not_applicable'}
        result.setdefault('limitations','图片覆盖范围以实际可见的图页为准。')
        return result
