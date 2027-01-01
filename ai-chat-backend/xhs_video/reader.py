"""Orchestrate Xiaohongshu dual-channel video reading on verified video detail screens."""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Callable

from .config import VideoReadingConfig, load_video_config, normalize_video_config
from .diandian import query_diandian_summary
from .extractor import analyze_video_audio, build_frames_from_screenshots, extract_keyframes
from .store import XhsVideoStore

_DURATION_DESC_RE = re.compile(r"已播放到\s*(\d+)分(\d+)秒[，,]\s*共\s*(\d+)分(\d+)秒")
_DURATION_CLOCK_RE = re.compile(r"^(\d{1,2}):([0-5]\d)$")


async def _emit_progress(message: str) -> None:
    try:
        from behavior_scheduler.execution_context import emit_tool_progress

        await emit_tool_progress(message)
    except Exception:
        pass


def extract_video_metadata(snapshot, *, fallback_title: str = "", fallback_author: str = "") -> dict[str, Any]:
    """Parse author, unfolded caption, title preview, and duration from a video detail UI dump."""
    if not snapshot or not snapshot.available:
        return {
            "note_author": fallback_author.strip(),
            "note_title": fallback_title.strip(),
            "note_body": "",
            "duration_seconds": None,
            "played_seconds": None,
        }
    author = ""
    caption_desc = ""
    caption_text = ""
    duration_seconds: int | None = None
    played_seconds: int | None = None

    for node in snapshot.root.iter("node"):
        res_id = (node.get("resource-id") or "").strip()
        if res_id.endswith("/matrixNickNameView") and not author:
            cand = (node.get("text") or "").strip()
            if cand:
                author = cand
        elif res_id.endswith("/noteContentText") and not (caption_desc or caption_text):
            caption_desc = (node.get("content-desc") or "").strip()
            caption_text = (node.get("text") or "").strip()
        desc = (node.get("content-desc") or "").strip()
        if desc and duration_seconds is None:
            m = _DURATION_DESC_RE.search(desc)
            if m:
                played_seconds = int(m[1]) * 60 + int(m[2])
                duration_seconds = int(m[3]) * 60 + int(m[4])
        elif duration_seconds is None:
            # Fallback if only total mm:ss clock node exists
            txt = (node.get("text") or "").strip()
            if _DURATION_CLOCK_RE.fullmatch(txt):
                # Do not override if multiple ambiguous clocks exist without descriptor
                pass

    note_body = caption_desc or caption_text
    if not author:
        author = fallback_author.strip()
    note_title = ""
    if note_body:
        first_line = next((line.strip() for line in note_body.splitlines() if line.strip()), "")
        note_title = " ".join(first_line.split())[:60]
    if not note_title:
        note_title = fallback_title.strip()

    return {
        "note_author": author,
        "note_title": note_title,
        "note_body": note_body,
        "duration_seconds": duration_seconds,
        "played_seconds": played_seconds,
    }


def _card_field(card: Any, attr: str, default: str = "") -> str:
    if card is None:
        return default
    if isinstance(card, dict):
        return str(card.get(attr, default) or default)
    return str(getattr(card, attr, default) or default)


async def read_video_post(
    source,
    serial: str,
    detail_snapshot,
    *,
    card: Any = None,
    profile_id: str = "",
    cfg: VideoReadingConfig | None = None,
    store: XhsVideoStore | None = None,
    compose_fn: Callable[[tuple[int, int, int, int], str], Any] | None = None,
    work_dir: str | Path | None = None,
    capture_comment_locator: bool = True,
) -> dict[str, Any]:
    """Read an already-opened video post via enabled Channel 1 (frames/audio) & Channel 2 (Diandian)."""
    active_cfg = normalize_video_config(cfg if cfg is not None else load_video_config())
    active_store = store or XhsVideoStore()

    card_title = _card_field(card, "title")
    card_text = _card_field(card, "text")
    fallback_title = card_title or next((ln.strip()[:80] for ln in card_text.splitlines() if ln.strip()), "")
    fallback_author = _card_field(card, "author")
    meta = extract_video_metadata(
        detail_snapshot,
        fallback_title=fallback_title,
        fallback_author=fallback_author,
    )
    author = meta["note_author"]
    body = meta["note_body"]
    title = meta["note_title"] or fallback_title or "未显示独立标题的视频"
    duration_seconds = meta["duration_seconds"]

    video_identity = active_store.make_video_identity(author, title, body, duration_seconds)
    channel_sig = active_store.make_channel_signature(active_cfg)

    cached = active_store.get_cached(video_identity, channel_sig)
    need_frames = active_cfg.frames_enabled
    need_diandian = active_cfg.diandian_enabled
    cached_payload: dict[str, Any] | None = None
    cached_vr: dict[str, Any] = {}
    cached_frames: list[dict[str, Any]] = []
    if cached:
        cached_payload = dict(cached["payload"])
        cached_vr = dict(cached_payload.get("video_reading") or {})
        cached_frames = list(cached.get("frames") or [])
        need_frames = bool(active_cfg.frames_enabled and not cached_frames)
        need_diandian = bool(active_cfg.diandian_enabled and not str(cached_vr.get("diandian_summary") or "").strip())
        if not need_frames and not need_diandian:
            cached_vr["cache_hit"] = True
            cached_payload["video_reading"] = cached_vr
            if cached_frames:
                cached_payload["frames"] = cached_frames
            return cached_payload

    frames: list[dict[str, Any]] = []
    channels_used: list[str] = []
    sampled_range: list[float] = [0.0, 0.0]
    audio_res: dict[str, Any] = {
        "audio_scope": "disabled",
        "transcript": "",
        "music_analysis": None,
        "note": "",
    }
    diandian_res: dict[str, Any] = {
        "status": "disabled",
        "summary": "",
        "source_note": "",
        "error": "",
    }
    channel1_error = ""
    capture_mode = "none"
    if cached_payload is not None and active_cfg.frames_enabled and not need_frames:
        frames = list(cached_frames)
        sampled_range = list(cached_vr.get("sampled_range_seconds") or [0.0, 0.0])
        if duration_seconds is None and cached_vr.get("duration_seconds") is not None:
            duration_seconds = int(cached_vr["duration_seconds"])
        capture_mode = str(cached_vr.get("capture_mode") or "none")
        audio_res = {
            "audio_scope": str(cached_vr.get("audio_scope") or "disabled"),
            "transcript": str(cached_vr.get("audio_transcript") or ""),
            "music_analysis": cached_vr.get("music_analysis"),
            "note": str(cached_vr.get("audio_note") or ""),
        }
        if frames:
            channels_used.append("local_keyframes")
        if audio_res["transcript"] or audio_res["music_analysis"]:
            channels_used.append("local_audio")
    if cached_payload is not None and active_cfg.diandian_enabled and not need_diandian:
        diandian_res = {
            "status": "ok",
            "summary": str(cached_vr.get("diandian_summary") or ""),
            "source_note": str(cached_vr.get("diandian_source_note") or ""),
            "error": "",
        }
    local_mp4: Path | None = None
    local_analysis_task: asyncio.Task[dict[str, Any]] | None = None

    async def _analyze_mp4(mp4_path: Path, is_scrcpy: bool) -> dict[str, Any]:
        frames_coro = asyncio.to_thread(
            extract_keyframes,
            str(mp4_path),
            preset=active_cfg.frame_preset,
            max_duration_seconds=active_cfg.max_duration_seconds,
        )
        if active_cfg.audio_analysis_enabled:
            extracted_res, loc_audio = await asyncio.gather(
                frames_coro,
                asyncio.to_thread(analyze_video_audio, str(mp4_path)),
            )
        else:
            extracted_res = await frames_coro
            loc_audio = {
                "audio_scope": "disabled",
                "transcript": "",
                "music_analysis": None,
                "note": "",
            }
        loc_frames = list(extracted_res.get("frames") or [])
        loc_range = list(extracted_res.get("sampled_range_seconds") or [0.0, 0.0])
        loc_dur = (
            int(round(float(extracted_res["duration_seconds"])))
            if (duration_seconds is None and extracted_res.get("duration_seconds"))
            else None
        )
        if is_scrcpy:
            loc_cap = (
                "scrcpy_av"
                if (active_cfg.audio_analysis_enabled and loc_audio.get("audio_scope") != "no_audio_track")
                else "scrcpy_video"
            )
        else:
            loc_cap = "screenrecord"
        return {
            "frames": loc_frames,
            "sampled_range": loc_range,
            "duration_seconds": loc_dur,
            "audio_res": loc_audio,
            "capture_mode": loc_cap,
            "channel1_error": "",
        }

    async def _analyze_snapshots(snaps_list: list[tuple[float, bytes]]) -> dict[str, Any]:
        extracted_res = await asyncio.to_thread(
            build_frames_from_screenshots,
            snaps_list,
            preset=active_cfg.frame_preset,
            total_duration=float(duration_seconds or 0),
        )
        loc_frames = list(extracted_res.get("frames") or [])
        loc_range = list(extracted_res.get("sampled_range_seconds") or [0.0, 0.0])
        loc_audio: dict[str, Any] = {
            "audio_scope": "screencap_no_audio" if active_cfg.audio_analysis_enabled else "disabled",
            "transcript": "",
            "music_analysis": None,
            "note": "当前手机通过定时截屏采集关键帧，不含音轨。" if active_cfg.audio_analysis_enabled else "",
        }
        return {
            "frames": loc_frames,
            "sampled_range": loc_range,
            "duration_seconds": None,
            "audio_res": loc_audio,
            "capture_mode": "screencap_timed" if loc_frames else "none",
            "channel1_error": "" if loc_frames else "screencap_fallback_empty",
        }

    try:
        # Phase 1 (phone-exclusive): Capture video+audio or timed screenshots before any overlay opens.
        if need_frames:
            clip_dur = (
                min(active_cfg.max_duration_seconds, max(8, duration_seconds + 2))
                if isinstance(duration_seconds, int) and duration_seconds > 0
                else min(active_cfg.max_duration_seconds, 18)
            )
            await _emit_progress(f"正在采集小红书视频画面与音轨（最多 {clip_dur} 秒）…")
            base_dir = Path(work_dir) if work_dir else Path(tempfile.gettempdir())
            base_dir.mkdir(parents=True, exist_ok=True)
            local_mp4 = base_dir / f"xhs_clip_{os.getpid()}_{video_identity[:12]}.mp4"
            try:
                ok = False
                rec_err = ""
                used_scrcpy = False
                if hasattr(source, "record_video_with_scrcpy"):
                    ok, rec_err = await source.record_video_with_scrcpy(
                        serial,
                        clip_dur,
                        str(local_mp4),
                        include_audio=active_cfg.audio_analysis_enabled,
                    )
                    used_scrcpy = bool(ok)
                if not ok:
                    ok, fallback_err = await source.record_video_clip(serial, clip_dur, str(local_mp4))
                    rec_err = fallback_err or rec_err
                if ok and local_mp4.is_file() and local_mp4.stat().st_size > 0:
                    local_analysis_task = asyncio.create_task(_analyze_mp4(local_mp4, used_scrcpy))
                    await asyncio.sleep(0)
                elif hasattr(source, "capture_video_screenshots"):
                    channel1_error = rec_err or "screenrecord_failed"
                    preset_targets = {"economy": 8, "standard": 7, "detailed": 12}
                    target_n = preset_targets.get(active_cfg.frame_preset, 7)
                    if isinstance(duration_seconds, int) and 0 < duration_seconds <= 8:
                        target_n = min(target_n, 6)
                    await _emit_progress("当前手机未开放 screenrecord，自动改用定时截屏采集关键帧…")
                    snaps = await source.capture_video_screenshots(
                        serial,
                        target_frames=target_n,
                        duration_seconds=duration_seconds,
                        max_duration_seconds=active_cfg.max_duration_seconds,
                    )
                    if snaps:
                        local_analysis_task = asyncio.create_task(_analyze_snapshots(snaps))
                        await asyncio.sleep(0)
                    else:
                        channel1_error = "screencap_fallback_empty"
                else:
                    channel1_error = rec_err or "screenrecord_failed"
            except Exception as exc:
                channel1_error = type(exc).__name__

        # Phase 2 (pipelined): Run Channel 2 ('问点点') on the phone while PC threads finish frames + audio.
        if need_diandian:
            await _emit_progress(
                "正在同步进行本地抽帧/音轨分析，并向小红书「点点」询问视频摘要…"
                if local_analysis_task is not None
                else "正在向小红书内置助手「点点」询问视频摘要…"
            )
            diandian_res = await query_diandian_summary(
                source,
                serial,
                detail_snapshot,
                store=active_store,
                cfg=active_cfg,
                video_identity=video_identity,
                compose_fn=compose_fn,
            )
            if diandian_res.get("guard"):
                return {
                    "status": diandian_res["guard"],
                    "error": diandian_res["guard"],
                    "title": title[:200],
                }
        elif local_analysis_task is not None:
            await _emit_progress("正在本地提取视频关键帧并解析音轨…")

        # Phase 3: Gather completed PC analysis and merge channel results cleanly.
        if local_analysis_task is not None:
            try:
                loc = await local_analysis_task
                frames = list(loc.get("frames") or [])
                sampled_range = list(loc.get("sampled_range") or [0.0, 0.0])
                if duration_seconds is None and loc.get("duration_seconds") is not None:
                    duration_seconds = int(loc["duration_seconds"])
                audio_res = dict(loc.get("audio_res") or audio_res)
                capture_mode = str(loc.get("capture_mode") or "none")
                channel1_error = str(loc.get("channel1_error") or "")
                if frames:
                    channels_used.append("local_keyframes")
                if audio_res.get("transcript") or audio_res.get("music_analysis"):
                    channels_used.append("local_audio")
            except Exception as exc:
                channel1_error = type(exc).__name__

        if diandian_res.get("status") == "ok" and diandian_res.get("summary") and "diandian_summary" not in channels_used:
            channels_used.append("diandian_summary")
    finally:
        if local_analysis_task is not None and not local_analysis_task.done():
            try:
                await local_analysis_task
            except Exception:
                pass
        if local_mp4 is not None and local_mp4.is_file():
            try:
                local_mp4.unlink()
            except OSError:
                pass

    has_material = bool(frames or diandian_res.get("summary") or audio_res.get("transcript") or audio_res.get("music_analysis"))
    if not has_material:
        error_code = channel1_error or diandian_res.get("error") or "video_read_failed"
        return {
            "status": "video_read_failed",
            "error": error_code,
            "title": title[:200],
            "note_author": author,
            "article_text": body,
            "video_reading": {
                "version": 1,
                "channels_used": channels_used,
                "channel1_error": channel1_error,
                "diandian_status": diandian_res.get("status", "disabled"),
                "diandian_error": diandian_res.get("error", ""),
                "audio_scope": audio_res.get("audio_scope", "disabled"),
                "has_material": False,
            },
        }

    # Capture verified comment locator while still on the video detail screen.
    comment_locator = None
    if capture_comment_locator and (author or body.strip()):
        if profile_id and author:
            comment_locator = {
                "version": 1,
                "profile_id": profile_id,
                "note_title": "",
                "note_author": author,
                "note_body": body,
                "note_kind": "video",
            }
        else:
            try:
                from xhs_interactions.post_navigation import capture_locator

                current_snap = await source._dump_ui(serial)
                if current_snap.available and not source._guard_snapshot(current_snap):
                    comment_locator = await capture_locator(source, serial, current_snap)
            except Exception:
                comment_locator = None
    if comment_locator is None and cached_payload and isinstance(cached_payload.get("comment_locator"), dict):
        comment_locator = dict(cached_payload["comment_locator"])

    limitations_parts: list[str] = []
    if "local_keyframes" in channels_used:
        limitations_parts.append(
            f"本地抽帧采自 {sampled_range[0]:.0f}–{sampled_range[1]:.0f} 秒（原时长 {duration_seconds if duration_seconds is not None else '未知'} 秒），属关键帧采样而非逐帧连续观看"
        )
    if active_cfg.frames_enabled and active_cfg.audio_analysis_enabled:
        if audio_res.get("audio_scope") != "analyzed":
            limitations_parts.append(audio_res.get("note") or f"音轨状态：{audio_res.get('audio_scope')}")
    elif active_cfg.frames_enabled:
        limitations_parts.append("本次未开启本地音轨分析")
    if diandian_res.get("summary"):
        limitations_parts.append(diandian_res["source_note"])
    elif active_cfg.diandian_enabled and diandian_res.get("error"):
        limitations_parts.append(f"本次「问点点」未返回摘要（{diandian_res['error']}）")

    summary_parts = []
    if body:
        summary_parts.append(body[:300])
    if diandian_res.get("summary"):
        summary_parts.append("【点点视频摘要】" + diandian_res["summary"][:500])
    if audio_res.get("transcript"):
        summary_parts.append("【语音转写】" + audio_res["transcript"][:600])
    music_struct = audio_res.get("music_analysis") or {}
    if isinstance(music_struct, dict) and music_struct.get("structure_summary"):
        summary_parts.append("【配乐分析】" + str(music_struct["structure_summary"])[:250])
    content_summary = "\n".join(summary_parts) or f"视频《{title}》"

    video_reading = {
        "version": 1,
        "video_identity": video_identity,
        "channels_used": channels_used,
        "duration_seconds": duration_seconds,
        "sampled_range_seconds": sampled_range,
        "frame_preset": active_cfg.frame_preset if frames else "",
        "frame_count": len(frames),
        "capture_mode": capture_mode,
        "audio_scope": audio_res.get("audio_scope", "disabled"),
        "audio_note": audio_res.get("note", ""),
        "audio_transcript": audio_res.get("transcript", ""),
        "music_analysis": audio_res.get("music_analysis"),
        "diandian_summary": diandian_res.get("summary", ""),
        "diandian_source_note": diandian_res.get("source_note", "") if diandian_res.get("summary") else "",
        "diandian_status": diandian_res.get("status", "disabled"),
        "diandian_error": diandian_res.get("error", ""),
        "cache_hit": False,
        "has_material": True,
    }

    digest_basis = _card_field(card, "fingerprint") or _card_field(card, "key")
    source_id = digest_basis or ("xhs-video:" + hashlib.sha256((video_identity + "\n" + profile_id).encode()).hexdigest()[:32])
    payload: dict[str, Any] = {
        "status": "success",
        "source_id": source_id,
        "source_url": "",
        "title": title[:200],
        "note_author": author,
        "article_text": body,
        "content_summary": content_summary,
        "ui_text": detail_snapshot.text[:6000] if getattr(detail_snapshot, "text", None) else "",
        "post_verified": True,
        "video_reading": video_reading,
        "coverage": {
            "text": "native_video_caption" if body else "none",
            "images": f"video_keyframes_{active_cfg.frame_preset}" if frames else "none",
            "video": "+".join(channels_used),
        },
        "limitations": "；".join(limitations_parts) + ("。" if limitations_parts else ""),
    }
    if frames:
        payload["frames"] = frames
        payload["screenshot_sha256"] = frames[0]["screenshot_sha256"]
        payload["screenshot_bytes"] = frames[0]["screenshot_bytes"]
    if comment_locator:
        payload["comment_locator"] = comment_locator

    skip_silent_cache = (
        active_cfg.frames_enabled
        and active_cfg.audio_analysis_enabled
        and audio_res.get("audio_scope") == "silent_audio_track"
    )
    if not skip_silent_cache:
        active_store.save_cached(
            video_identity=video_identity,
            author=author,
            title=title,
            channel_signature=channel_sig,
            payload={k: v for k, v in payload.items() if k != "frames"},
            frames=frames,
        )
    return payload
