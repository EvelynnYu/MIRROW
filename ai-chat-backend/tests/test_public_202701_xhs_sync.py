"""Offline public regression suite for the 2027-01-01 Xiaohongshu sync."""
from __future__ import annotations

import asyncio
import base64
import importlib.util
import io
import json
import logging
import shutil
import subprocess
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from android_device_gateway.gateway import (
    AdbCommandResult as GwCommandResult,
    AdbDeviceGateway,
    DeviceLeaseManager,
    UI_DUMP_PATH,
    is_ui_dump_failed,
)
from behavior_scheduler.base_tool import ToolResult, ToolStatus
from behavior_scheduler.social_receipts import browse as render_browse
from routers import xhs_posts_router
from wander_manager.xiaohongshu_adb import (
    REMOTE_UI_DUMP_PATH,
    REMOTE_VIDEO_CAPTURE_PATH,
    AdbCommandResult,
    AdbXiaohongshuSource,
    parse_ui_dump,
    visible_cards,
)
from wander_manager.xiaohongshu_handler import BrowseXiaohongshuHandler
from wander_manager.xhs_gallery_review import reading_contract
from wander_manager.xhs_profile_navigation import ProfileNavigator, profile_cards
from wander_manager.xhs_request import material_for_ai
from xhs_interactions.doctor import diagnose_environment, diagnose_live_screen
from xhs_interactions.native import (
    NativeInbox,
    _is_reply_action_label,
    _reply_word_subbox,
    as_row,
    is_comment_layout_trigger,
    is_safe_back_editor,
    matches_notification_comment,
)
from xhs_interactions.post_navigation import (
    capture_locator,
    note_material,
    open_post,
    prepare_post,
    scaled_swipe,
    verify_post,
)
from xhs_interactions.ui_selectors import XHS_SELECTORS_VERSION
from xhs_video.config import (
    VideoReadingConfig,
    estimate_video_tokens,
    find_scrcpy,
    load_video_config,
    normalize_video_config,
    save_video_config,
    tool_availability,
    video_reading_allowed,
)
from xhs_video.diandian import (
    DIANDIAN_PROMPT,
    DIANDIAN_SOURCE_TAG,
    extract_diandian_reply,
    find_diandian_button,
    find_diandian_editor,
    find_diandian_send_button,
    find_share_button,
    has_any_editor,
    is_diandian_overlay,
    is_diandian_reply_complete,
    query_diandian_summary,
)
from xhs_video.extractor import (
    analyze_video_audio,
    build_frames_from_screenshots,
    extract_keyframes,
)
from xhs_video.reader import extract_video_metadata, read_video_post
from xhs_video.store import XhsVideoStore


VIDEO_DETAIL_XML = """<hierarchy><node package="com.xingin.xhs" bounds="[0,0][1080,2290]">
<node class="android.view.ViewGroup" content-desc="暂停" bounds="[0,0][1080,2290]">
  <node resource-id="com.xingin.xhs:id/matrixNickNameView" class="android.widget.TextView" text="测试视频作者" clickable="true" bounds="[186,1935][522,2009]"/>
  <node resource-id="com.xingin.xhs:id/noteContentText" class="android.widget.TextView" text="简短展示..." content-desc="完整展开的测试视频文案第一行&#10;第二行补充细节" bounds="[48,2050][1032,2116]"/>
</node>
<node class="android.widget.FrameLayout" content-desc="已播放到0分3秒，共0分12秒" bounds="[0,2200][1080,2240]"/>
<node class="android.widget.ImageView" clickable="true" content-desc="分享" bounds="[948,152][1032,236]"/>
<node class="android.widget.Button" clickable="true" content-desc="评论 18" bounds="[846,2268][1080,2290]"/>
</node></hierarchy>"""

SHARE_SHEET_XML = """<hierarchy><node package="com.xingin.xhs" bounds="[0,0][1080,2290]">
<node class="android.widget.Button" clickable="false" content-desc="问点点" bounds="[45,2100][231,2290]"/>
<node class="android.widget.Button" clickable="true" content-desc="微信好友" bounds="[260,2100][446,2290]"/>
</node></hierarchy>"""

DIANDIAN_OPEN_XML = """<hierarchy><node package="com.xingin.xhs" bounds="[0,0][1080,2290]">
<node class="android.widget.TextView" text="点点" bounds="[96,760][220,820]"/>
<node class="android.widget.TextView" text="笔记 | 完整展开的测试视频文案" bounds="[96,840][984,910]"/>
<node package="com.xingin.xhs" class="android.widget.EditText" focused="true" showing-hint="true" text="对视频总结或提问..." hint="对视频总结或提问..." bounds="[180,1365][789,1431]"/>
<node package="com.xingin.xhs" class="android.widget.ImageView" clickable="true" bounds="[927,1362][996,1431]"/>
<node class="android.widget.TextView" text="内容由AI生成" bounds="[420,2230][660,2270]"/>
</node></hierarchy>"""

DIANDIAN_DONE_XML = """<hierarchy><node package="com.xingin.xhs" bounds="[0,0][1080,2290]">
<node class="android.widget.TextView" text="点点" bounds="[96,760][220,820]"/>
<node class="android.widget.TextView" text="笔记 | 完整展开的测试视频文案" bounds="[96,840][984,910]"/>
<node package="com.xingin.xhs" class="android.widget.TextView" text="请客观总结这个视频的画面内容和主要信息" bounds="[200,920][984,980]"/>
<node class="android.widget.TextView" text="&#x200b;视频里先展示了桌上的手工咖啡器具，随后呈现慢镜头手冲过程。&#xfffc;" bounds="[96,1000][984,1260]"/>
<node class="android.widget.TextView" text="发消息或按住说话..." bounds="[180,2130][760,2190]"/>
<node class="android.widget.ImageView" content-desc="拍照" clickable="true" bounds="[860,2120][940,2200]"/>
<node class="android.widget.TextView" text="内容由AI生成" bounds="[420,2230][660,2270]"/>
</node></hierarchy>"""


class FakeAdb:
    def __init__(self, *, battery: str, dumps: list[str], screenshot: bytes = b"png"):
        self.battery = battery
        self.dumps = list(dumps)
        self.screenshot = screenshot
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, argv, _timeout=0.0):
        args = tuple(argv)
        self.calls.append(args)
        if args == ("adb", "devices"):
            return AdbCommandResult(stdout="List of devices attached\nopaque-phone\tdevice\n")
        if args[-2:] == ("dumpsys", "battery"):
            return AdbCommandResult(stdout=self.battery)
        if args[-1:] == ("get-state",):
            return AdbCommandResult(stdout="device\n")
        if args[-3:] == ("dumpsys", "window", "policy"):
            return AdbCommandResult(stdout="mShowingLockscreen=false\n")
        if args[-3:] == ("uiautomator", "dump", REMOTE_UI_DUMP_PATH):
            return AdbCommandResult(stdout=f"UI hierchary dumped to: {REMOTE_UI_DUMP_PATH}\n")
        if args[-2:] == ("cat", REMOTE_UI_DUMP_PATH):
            return AdbCommandResult(stdout=self.dumps.pop(0) if self.dumps else VIDEO_DETAIL_XML)
        if args[-2:] == ("screencap", "-p"):
            return AdbCommandResult(stdout=self.screenshot)
        return AdbCommandResult(stdout="")


def _make_synthetic_video(mp4_path: Path, *, with_audio: bool = False) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise unittest.SkipTest("ffmpeg not installed")
    cmd = [ffmpeg, "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=10:duration=6"]
    if with_audio:
        cmd.extend(["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=22050:duration=6"])
    cmd.extend(["-c:v", "libx264", "-pix_fmt", "yuv420p"])
    if with_audio:
        cmd.extend(["-c:a", "aac", "-shortest"])
    cmd.append(str(mp4_path))
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0 or not mp4_path.is_file():
        raise unittest.SkipTest(f"synthetic video build skipped: {proc.stderr[:200]}")


def _comment_node(author: str, body: str, top: int, indent: int = 0) -> str:
    left = 183 + indent
    return (
        f'<node package="com.xingin.xhs" class="android.widget.LinearLayout" clickable="true" '
        f'bounds="[{indent},{top}][1080,{top + 240}]">'
        f'<node package="com.xingin.xhs" class="android.widget.TextView" clickable="true" '
        f'text="{author}" bounds="[{left},{top}][800,{top + 60}]"/>'
        f'<node package="com.xingin.xhs" class="android.widget.TextView" long-clickable="true" '
        f'text="{body}" bounds="[{left},{top + 65}][1035,{top + 160}]"/>'
        f'<node package="com.xingin.xhs" class="android.widget.TextView" '
        f'text="刚刚 回复" bounds="[{left},{top + 180}][500,{top + 220}]"/>'
        f"</node>"
    )


class Public202701XhsVideoConfigAndStoreTests(unittest.TestCase):
    def test_default_off_atomic_save_and_estimates(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "xhs_browse_config.json"
            cfg_path.write_text(json.dumps({"user_account_name": "测试伙伴"}, ensure_ascii=False), encoding="utf-8")
            default = load_video_config(cfg_path)
            self.assertFalse(default.enabled)
            self.assertFalse(video_reading_allowed(default, is_human_profile=True))

            saved = save_video_config(
                {
                    "enabled": True,
                    "frames_enabled": True,
                    "frame_preset": "economy",
                    "max_duration_seconds": 999,
                    "diandian_enabled": True,
                },
                cfg_path,
            )
            self.assertTrue(saved.enabled)
            self.assertEqual(saved.frame_preset, "economy")
            self.assertEqual(saved.max_duration_seconds, 300)
            self.assertTrue(saved.diandian_enabled)
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(raw["user_account_name"], "测试伙伴")
            self.assertEqual(load_video_config(cfg_path), saved)

        enabled_cfg = normalize_video_config({"enabled": True, "frames_enabled": True})
        self.assertTrue(video_reading_allowed(enabled_cfg, is_human_profile=True))
        self.assertTrue(video_reading_allowed(enabled_cfg, is_human_profile=False))

        est_off = estimate_video_tokens({"enabled": False})
        self.assertFalse(est_off["enabled"])
        self.assertEqual(est_off["total_tokens_max"], 0)

        est_eco = estimate_video_tokens({"enabled": True, "frames_enabled": True, "frame_preset": "economy"})
        self.assertEqual((est_eco["image_count_min"], est_eco["image_count_max"]), (2, 3))

        est_dual = estimate_video_tokens({
            "enabled": True,
            "frames_enabled": True,
            "frame_preset": "detailed",
            "audio_analysis_enabled": True,
            "diandian_enabled": True,
        })
        self.assertEqual((est_dual["image_count_min"], est_dual["image_count_max"]), (10, 14))
        self.assertIn("ffmpeg_available", tool_availability())

    def test_store_cache_isolation_and_silent_audio_invalidation(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = XhsVideoStore(Path(tmp) / "reads.db")
            vid = store.make_video_identity("测试作者", "测试标题", "正文", 15)
            sig_eco = store.make_channel_signature(VideoReadingConfig(enabled=True, frame_preset="economy"))
            sig_std = store.make_channel_signature(VideoReadingConfig(enabled=True, frame_preset="standard"))
            store.save_cached(vid, "测试作者", "测试标题", sig_eco, {"status": "success", "title": "测试标题"}, [{"label": "video_sheet_1"}])
            self.assertIsNotNone(store.get_cached(vid, sig_eco))
            self.assertIsNone(store.get_cached(vid, sig_std))

            sig_aud = store.make_channel_signature(VideoReadingConfig(enabled=True, frames_enabled=True, audio_analysis_enabled=True))
            stale_silent = {
                "status": "success",
                "title": "测试视频",
                "video_reading": {
                    "audio_scope": "analyzed",
                    "audio_transcript": "",
                    "music_analysis": {"texture": {"brightness_hz": 0.0, "dynamic_contrast_db": 0.0}},
                },
            }
            store.save_cached(vid, "测试作者", "测试视频", sig_aud, stale_silent, [{"label": "f1"}])
            self.assertIsNone(store.get_cached(vid, sig_aud))

    def test_scrcpy_lookup_and_router_endpoints(self):
        with patch("shutil.which", return_value=None), patch("pathlib.Path.is_file", return_value=False):
            self.assertIsNone(find_scrcpy())
            self.assertFalse(tool_availability()["scrcpy_available"])
        with patch("shutil.which", side_effect=lambda name: "/usr/bin/scrcpy" if name in {"ffmpeg", "ffprobe", "scrcpy"} else None):
            self.assertEqual(find_scrcpy(), "/usr/bin/scrcpy")
            self.assertTrue(tool_availability()["scrcpy_available"])

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "xhs_browse_config.json"
            app = FastAPI()
            app.include_router(xhs_posts_router.router)
            client = TestClient(app)
            with patch.object(xhs_posts_router, "load_video_config", side_effect=lambda: load_video_config(cfg_path)), \
                 patch.object(xhs_posts_router, "save_video_config", side_effect=lambda d: save_video_config(d, cfg_path)):
                r_get = client.get("/api/xhs-posts/video-config")
                self.assertEqual(r_get.status_code, 200)
                self.assertFalse(r_get.json()["config"]["enabled"])
                r_put = client.put("/api/xhs-posts/video-config", json={
                    "enabled": True,
                    "frames_enabled": True,
                    "frame_preset": "economy",
                    "max_duration_seconds": 45,
                    "audio_analysis_enabled": True,
                    "diandian_enabled": True,
                })
                self.assertEqual(r_put.status_code, 200)
                self.assertTrue(r_put.json()["config"]["enabled"])
                self.assertEqual(r_put.json()["config"]["frame_preset"], "economy")


class Public202701XhsVideoExtractorAndDiandianTests(unittest.TestCase):
    def test_diandian_xml_and_query_use_public_ai_wording(self):
        self.assertIn("非 AI 亲眼看画面或亲耳听原声", DIANDIAN_SOURCE_TAG)
        self.assertNotIn(" K ", DIANDIAN_SOURCE_TAG)

        detail = parse_ui_dump(VIDEO_DETAIL_XML)
        share = parse_ui_dump(SHARE_SHEET_XML)
        open_dd = parse_ui_dump(DIANDIAN_OPEN_XML)
        done_dd = parse_ui_dump(DIANDIAN_DONE_XML)

        self.assertEqual(find_share_button(detail), (948, 152, 1032, 236))
        self.assertEqual(find_diandian_button(share), (45, 2100, 231, 2290))
        self.assertTrue(is_diandian_overlay(open_dd))
        editor_box = find_diandian_editor(open_dd)
        self.assertEqual(editor_box, (180, 1365, 789, 1431))
        self.assertEqual(find_diandian_send_button(open_dd, editor_box), (927, 1362, 996, 1431))
        self.assertTrue(is_diandian_reply_complete(done_dd))
        self.assertEqual(
            extract_diandian_reply(done_dd, DIANDIAN_PROMPT),
            "视频里先展示了桌上的手工咖啡器具，随后呈现慢镜头手冲过程。",
        )
        self.assertFalse(has_any_editor(done_dd))
        self.assertTrue(is_safe_back_editor([as_row(n) for n in open_dd.root.iter("node")]))
        draft_dd = parse_ui_dump(
            DIANDIAN_OPEN_XML.replace('showing-hint="true" text="对视频总结或提问..."', 'showing-hint="false" text="用户草稿"')
        )
        self.assertFalse(is_safe_back_editor([as_row(n) for n in draft_dd.root.iter("node")]))

        with tempfile.TemporaryDirectory() as tmp:
            store = XhsVideoStore(Path(tmp) / "reads.db")
            runner = FakeAdb(
                battery="level: 100\nstatus: 5\nplugged: 2\n",
                dumps=[SHARE_SHEET_XML, DIANDIAN_OPEN_XML, DIANDIAN_OPEN_XML, DIANDIAN_DONE_XML, DIANDIAN_DONE_XML, VIDEO_DETAIL_XML],
            )
            source = AdbXiaohongshuSource(
                command_runner=runner,
                lease_manager=DeviceLeaseManager(memory_only=True),
                sleeper=lambda _: asyncio.sleep(0),
            )
            composed = []

            async def fake_compose(box, txt):
                composed.append((box, txt))
                return True

            res = asyncio.run(
                query_diandian_summary(
                    source,
                    "dev-1",
                    detail,
                    store=store,
                    cfg=VideoReadingConfig(enabled=True, diandian_enabled=True),
                    video_identity="vid-1",
                    compose_fn=fake_compose,
                )
            )
            self.assertEqual(res["status"], "ok")
            self.assertIn("手冲过程", res["summary"])
            self.assertEqual(composed[0][1], DIANDIAN_PROMPT)

    def test_screenshots_fallback_reader_handler_and_receipt(self):
        snaps = []
        for idx, color in enumerate([(200, 30, 30), (30, 200, 30), (30, 30, 200), (200, 200, 30), (180, 50, 180)]):
            buf = io.BytesIO()
            Image.new("RGB", (320, 480), color=color).save(buf, format="PNG")
            snaps.append((float(idx * 2), buf.getvalue()))

        eco = build_frames_from_screenshots(snaps, preset="economy", total_duration=12.0)
        self.assertGreaterEqual(eco["output_image_count"], 1)
        self.assertTrue(eco["frames"][0]["label"].startswith("video_sheet_"))
        contract = reading_contract([(f["label"], "data:image/png;base64," + f["screenshot_base64"]) for f in eco["frames"]])
        self.assertIn("视频关键帧", contract)

        detail_snap = parse_ui_dump(VIDEO_DETAIL_XML)
        meta = extract_video_metadata(detail_snap, fallback_title="测试视频作者 18")
        self.assertTrue(meta["note_title"].startswith("完整展开的测试视频文案第一行"))

        class FallbackOnlySource(AdbXiaohongshuSource):
            async def record_video_clip(self, serial, duration_seconds, local_path):
                return False, "screenrecord_unavailable"

            async def capture_video_screenshots(self, serial, *, target_frames, duration_seconds, max_duration_seconds):
                return snaps

        with tempfile.TemporaryDirectory() as tmp:
            store = XhsVideoStore(Path(tmp) / "fallback.db")
            runner = FakeAdb(
                battery="level: 100\nstatus: 5\nplugged: 2\n",
                dumps=[VIDEO_DETAIL_XML, '<hierarchy><node package="com.xingin.xhs" text="小红书号：tester-id"/></hierarchy>', VIDEO_DETAIL_XML],
            )
            source = FallbackOnlySource(
                command_runner=runner,
                lease_manager=DeviceLeaseManager(memory_only=True),
                sleeper=lambda _: asyncio.sleep(0),
            )
            res = asyncio.run(
                read_video_post(
                    source,
                    "dev-1",
                    detail_snap,
                    card=SimpleNamespace(text="测试视频作者 18", fingerprint="fp1"),
                    cfg=VideoReadingConfig(enabled=True, frames_enabled=True, frame_preset="economy", audio_analysis_enabled=True, diandian_enabled=False),
                    store=store,
                    work_dir=tmp,
                )
            )
            self.assertEqual(res["status"], "success")
            self.assertEqual(res["video_reading"]["capture_mode"], "screencap_timed")
            self.assertEqual(res["comment_locator"]["profile_id"], "tester-id")

            # Cache hit skips duplicate capture
            res2 = asyncio.run(
                read_video_post(
                    source,
                    "dev-1",
                    detail_snap,
                    cfg=VideoReadingConfig(enabled=True, frames_enabled=True, frame_preset="economy", audio_analysis_enabled=True, diandian_enabled=False),
                    store=store,
                    work_dir=tmp,
                )
            )
            self.assertTrue(res2["video_reading"]["cache_hit"])

        class DiandianOnlyDevice:
            async def fetch_task(self, *, task, cursor=None, exclude_ids=None):
                return {
                    "status": "success",
                    "source_id": "vid-dd-only",
                    "title": "纯点点视频",
                    "article_text": "视频说明",
                    "content_summary": "【点点视频摘要】纯文字总结",
                    "video_reading": {
                        "version": 1,
                        "channels_used": ["diandian_summary"],
                        "diandian_summary": "纯文字总结",
                        "diandian_source_note": DIANDIAN_SOURCE_TAG,
                        "has_material": True,
                    },
                }

        handled = asyncio.run(BrowseXiaohongshuHandler(device_source=DiandianOnlyDevice()).fetch_one_post(task={"operation": "recommend", "count": 1}))
        self.assertEqual(handled["status"], "success")
        self.assertEqual(handled["media_observation"], "video_text_summary_for_review")
        self.assertEqual(handled["coverage"]["image_analysis"], "not_applicable")
        mat = material_for_ai(handled)
        self.assertIn("video_reading", mat)
        rendered = render_browse({"status": "success", "posts": [{"title": handled["title"], "node_id": "n1", "source_id": handled["source_id"], "material": mat}]})
        self.assertIn("点点", rendered)

    def test_optional_ffmpeg_keyframes_and_overlap_diandian(self):
        with tempfile.TemporaryDirectory() as tmp:
            silent_mp4 = Path(tmp) / "silent.mp4"
            _make_synthetic_video(silent_mp4, with_audio=False)
            eco = extract_keyframes(silent_mp4, preset="economy", max_duration_seconds=30)
            self.assertGreaterEqual(eco["output_image_count"], 1)
            self.assertEqual(analyze_video_audio(silent_mp4)["audio_scope"], "no_audio_track")

            store = XhsVideoStore(Path(tmp) / "overlap.db")
            analysis_started = threading.Event()
            diandian_entered = threading.Event()
            overlap_observed = {"during_analysis": False}

            class OverlapScrcpySource(AdbXiaohongshuSource):
                async def record_video_with_scrcpy(self, serial, duration_seconds, local_path, *, include_audio=True):
                    Path(local_path).write_bytes(b"overlap-mp4-bytes")
                    return True, ""

            source = OverlapScrcpySource(
                command_runner=FakeAdb(
                    battery="level: 100\nstatus: 5\nplugged: 2\n",
                    dumps=['<hierarchy><node package="com.xingin.xhs" text="小红书号：tester-id"/></hierarchy>', VIDEO_DETAIL_XML],
                ),
                lease_manager=DeviceLeaseManager(memory_only=True),
                sleeper=lambda _: asyncio.sleep(0),
            )
            fake_frame = {"label": "video_frame_1_0s", "page": 1, "timestamp_seconds": 0.0, "mime_type": "image/jpeg", "screenshot_base64": "AQID", "screenshot_sha256": "deadbeef", "screenshot_bytes": 3}

            def slow_analyze(_path):
                analysis_started.set()
                diandian_entered.wait(timeout=3.0)
                return {"audio_scope": "analyzed", "transcript": "[00:00–00:05] 并行音频", "music_analysis": {"bpm": 100.0, "structure_summary": "100 BPM"}, "note": "已解析音轨"}

            async def fake_diandian(*args, **kwargs):
                if await asyncio.to_thread(analysis_started.wait, 3.0):
                    overlap_observed["during_analysis"] = True
                diandian_entered.set()
                return {"status": "ok", "summary": "点点摘要并行返回", "source_note": DIANDIAN_SOURCE_TAG, "error": ""}

            with patch("xhs_video.reader.extract_keyframes", return_value={"frames": [fake_frame], "sampled_range_seconds": [0.0, 12.0], "duration_seconds": 12.0}), \
                 patch("xhs_video.reader.analyze_video_audio", side_effect=slow_analyze), \
                 patch("xhs_video.reader.query_diandian_summary", side_effect=fake_diandian):
                res = asyncio.run(read_video_post(
                    source,
                    "dev-1",
                    parse_ui_dump(VIDEO_DETAIL_XML),
                    card=SimpleNamespace(text="测试视频作者 12", fingerprint="fp-overlap"),
                    cfg=VideoReadingConfig(enabled=True, frames_enabled=True, audio_analysis_enabled=True, diandian_enabled=True),
                    store=store,
                    work_dir=tmp,
                ))
            self.assertTrue(overlap_observed["during_analysis"])
            self.assertEqual(res["video_reading"]["channels_used"], ["local_keyframes", "local_audio", "diandian_summary"])


class Public202701XhsInteractionsAndGatewayTests(unittest.IsolatedAsyncioTestCase):
    async def test_scaled_swipe_doctor_and_gateway_ui_dump_retry(self):
        dev1 = SimpleNamespace(swipe=AsyncMock(return_value=True))
        await scaled_swipe(SimpleNamespace(device=dev1, rows=[{"box": [0, 0, 1080, 2290]}]), 540, 1800, 540, 650)
        dev1.swipe.assert_awaited_once_with(540, 1800, 540, 650)

        dev2 = SimpleNamespace(swipe=AsyncMock(return_value=True))
        await scaled_swipe(SimpleNamespace(device=dev2, rows=[{"box": [0, 0, 1440, 3200]}]), 540, 1800, 540, 650, 700)
        dev2.swipe.assert_awaited_once_with(720, round(1800 * 3200 / 2290), 720, round(650 * 3200 / 2290), 700)

        fake_media = {
            "ffmpeg_available": False,
            "ffprobe_available": False,
            "scrcpy_available": False,
            "faster_whisper_available": False,
            "librosa_available": True,
            "audio_capture_note": "note",
        }
        with patch("shutil.which", return_value=None), \
             patch("xhs_video.config.find_scrcpy", return_value=None), \
             patch("xhs_video.config.tool_availability", return_value=fake_media):
            rep = diagnose_environment()
        self.assertEqual(rep["selectors_version"], XHS_SELECTORS_VERSION)
        self.assertFalse(rep["all_core_ready"])
        self.assertTrue(any("scrcpy" in h for h in rep["hints"]))

        drawer_xml = """<hierarchy><node package="com.xingin.xhs" bounds="[0,0][1080,2290]">
          <node resource-id="com.xingin.xhs:id/commentLayout" class="android.view.ViewGroup" bounds="[0,2232][1080,2290]">
            <node package="com.xingin.xhs" class="android.widget.EditText" clickable="true" enabled="true" focusable="false" focused="false" text="任何随机轮换文案" bounds="[90,2286][786,2290]"/>
          </node>
        </node></hierarchy>"""
        dres = diagnose_live_screen(drawer_xml)
        self.assertTrue(dres["has_comment_layout"])
        self.assertEqual(dres["comment_layout_trigger_count"], 1)
        self.assertTrue(dres["is_safe_back_editor"])

        vres = diagnose_live_screen(VIDEO_DETAIL_XML)
        self.assertTrue(vres["is_video_detail"])
        self.assertEqual(vres["note_kind"], "video")

        self.assertTrue(is_ui_dump_failed(GwCommandResult(returncode=0, stderr="ERROR: could not get idle state.\n")))

        xml_ok = '<hierarchy><node text="ok"/></hierarchy>'
        def gw_runner_retry(argv, _timeout=0.0):
            args = tuple(argv)
            if args == ("adb", "devices"):
                return GwCommandResult(stdout="List of devices attached\nphone-1\tdevice\n")
            if args[-3:] == ("uiautomator", "dump", UI_DUMP_PATH):
                return GwCommandResult(returncode=0, stderr="ERROR: could not get idle state.\n")
            if args[-4:] == ("uiautomator", "dump", "--compressed", UI_DUMP_PATH):
                return GwCommandResult(returncode=0, stdout=f"UI hierchary dumped to: {UI_DUMP_PATH}\n")
            if args[-2:] == ("cat", UI_DUMP_PATH):
                return GwCommandResult(returncode=0, stdout=xml_ok)
            return GwCommandResult()

        gw1 = AdbDeviceGateway(command_runner=gw_runner_retry, lease_manager=DeviceLeaseManager(memory_only=True))
        self.assertEqual(await gw1.ui_dump(), xml_ok)

        def gw_runner_stream(argv, _timeout=0.0):
            args = tuple(argv)
            if args == ("adb", "devices"):
                return GwCommandResult(stdout="List of devices attached\nphone-1\tdevice\n")
            if "uiautomator" in args and UI_DUMP_PATH in args:
                return GwCommandResult(returncode=0, stderr="ERROR: could not get idle state.\n")
            if args[-4:] == ("uiautomator", "dump", "--compressed", "/dev/tty"):
                return GwCommandResult(returncode=0, stdout=f"noise\n{xml_ok}\ntail")
            if args[-2:] == ("cat", UI_DUMP_PATH):
                raise AssertionError("stale file must not be read")
            return GwCommandResult()

        gw2 = AdbDeviceGateway(command_runner=gw_runner_stream, lease_manager=DeviceLeaseManager(memory_only=True))
        self.assertEqual(await gw2.ui_dump(), xml_ok)

    async def test_native_reply_labels_comment_layout_and_video_open_post(self):
        self.assertTrue(_is_reply_action_label("刚刚 回复 翻译"))
        self.assertIsNotNone(_reply_word_subbox("刚刚 回复 翻译", [180, 1000, 420, 1050]))
        self.assertTrue(matches_notification_comment("回复 @tester: 第一句\u00a0第二句", {"kind": "comment", "notification_text": "第一句  第二句"}, "tester"))

        profile_xml = '''<hierarchy><node package="com.xingin.xhs" bounds="[0,0][1080,2290]">
          <node text="小红书号：tester-id" bounds="[100,300][500,360]"/>
          <node content-desc="视频,测试视频笔记,来自测试伙伴,8小时前" bounds="[15,1400][533,2100]"/>
        </node></hierarchy>'''
        empty_xml = '<hierarchy><node package="com.xingin.xhs" bounds="[0,0][1080,2290]"/></hierarchy>'
        video_xml = '''<hierarchy><node package="com.xingin.xhs" bounds="[0,0][1080,2290]">
          <node resource-id="com.xingin.xhs:id/matrixNickNameView" text="测试伙伴" bounds="[186,2033][388,2107]"/>
          <node resource-id="com.xingin.xhs:id/noteContentText" content-desc="测试视频笔记&#10;完整正文" bounds="[48,2050][1032,2150]"/>
        </node></hierarchy>'''
        locator = {
            "version": 1,
            "profile_id": "tester-id",
            "note_title": "",
            "note_kind": "video",
            "note_author": "测试伙伴",
            "note_body": "测试视频笔记\n完整正文",
        }
        item = {"account": {"account_name": "AI"}, "source_ref": "sr1", "incoming": {"kind": "post", "post_locator": locator}}
        native = NativeInbox(device=SimpleNamespace(launch=AsyncMock(return_value=True), swipe=AsyncMock(return_value=True)))
        native.home = AsyncMock()
        native.click = AsyncMock()
        native.root = ET.fromstring("<hierarchy/>")
        native.rows = []
        obs_stage = iter([
            ET.fromstring('<hierarchy><node text="测试伙伴" bounds="[200,450][450,510]"/></hierarchy>'),
            ET.fromstring(profile_xml),
            ET.fromstring(empty_xml),
            ET.fromstring(video_xml),
        ])

        async def tap(row):
            if row.get("box") == [200, 450, 450, 510]:
                await native.observe()

        async def observe():
            native.root = next(obs_stage)
            native.rows = [
                {
                    "box": list(map(int, n.get("bounds").strip("[]").replace("][", ",").split(","))) if n.get("bounds") else [0, 0, 0, 0],
                    **n.attrib,
                }
                for n in native.root.iter("node")
            ]

        native.tap = tap
        native.observe = observe
        with patch("xhs_interactions.post_navigation.asyncio.sleep", new=AsyncMock()):
            target = await open_post(native, item)
        self.assertEqual(target["note_kind"], "video")
        native.device.swipe.assert_not_awaited()

        # Comment drawer rotating slogan trigger works for prepare_post and verify_post
        drawer_rows = [
            {"package": "com.xingin.xhs", "class": "android.view.ViewGroup", "resource-id": "com.xingin.xhs:id/commentLayout", "box": [0, 2232, 1080, 2290]},
            {"package": "com.xingin.xhs", "class": "android.widget.EditText", "clickable": "true", "enabled": "true", "focusable": "false", "focused": "false", "text": "随机互动标语", "box": [90, 2286, 786, 2290]},
        ]
        self.assertTrue(is_comment_layout_trigger(drawer_rows[1], drawer_rows))
        self.assertTrue(is_safe_back_editor(drawer_rows))
        self.assertFalse(is_safe_back_editor([drawer_rows[0], {**drawer_rows[1], "focusable": "true"}]))

        focused_composer = [{"package": "com.xingin.xhs", "class": "android.widget.EditText", "clickable": "true", "enabled": "true", "focusable": "true", "focused": "true", "text": "随机互动标语", "box": [90, 1200, 990, 1300]}]
        ready_composer = [{**focused_composer[0], "text": "新年快乐"}, {"package": "com.xingin.xhs", "class": "android.widget.TextView", "clickable": "true", "enabled": "true", "text": "发送", "box": [870, 1320, 1040, 1400]}]
        c_target = {"target_kind": "post", "source_ref": "ref", "note_kind": "video", "identity": "target"}
        c_item = {"account": {"account_name": "AI", "account_id": "ai-acc"}, "target": c_target, "text": "新年快乐"}
        p_native = NativeInbox(device=SimpleNamespace(compose_message=AsyncMock(return_value=True), swipe=AsyncMock(), back=AsyncMock()))
        p_native.root = ET.fromstring("<hierarchy/>")
        p_native.rows = drawer_rows
        p_native.tap = AsyncMock(side_effect=lambda _: setattr(p_native, "rows", focused_composer))
        p_native.observe = AsyncMock(side_effect=lambda: setattr(p_native, "rows", ready_composer))
        with patch("xhs_interactions.post_navigation.open_post", AsyncMock(return_value=c_target)), \
             patch("xhs_interactions.post_navigation.asyncio.sleep", new=AsyncMock()):
            prep = await prepare_post(p_native, c_item)
        self.assertTrue(prep["send_ready"])

        v_root = ET.fromstring(f'<hierarchy><node class="androidx.recyclerview.widget.RecyclerView">{_comment_node("AI", "新年快乐 ", 1000, 0)}</node></hierarchy>')
        v_native = SimpleNamespace(root=v_root, rows=drawer_rows, device=SimpleNamespace(swipe=AsyncMock(), back=AsyncMock()), observe=AsyncMock())
        v_native.tap = AsyncMock(side_effect=lambda _: setattr(v_native, "rows", [{"text": "小红书号：ai-acc"}]))
        with patch("xhs_interactions.post_navigation.open_post", AsyncMock(return_value=c_target)), \
             patch("xhs_interactions.post_navigation.asyncio.sleep", new=AsyncMock()):
            proof = await verify_post(v_native, c_item)
        self.assertIsNotNone(proof)
        self.assertTrue(proof["verified"])


class Public202701XhsActionsAndAdbTests(unittest.IsolatedAsyncioTestCase):
    async def test_wrapped_video_and_live_cards_and_adb_whitelist(self):
        wrapped_mix = parse_ui_dump("""<hierarchy><node package="com.xingin.xhs" bounds="[0,0][1080,2290]">
        <node package="com.xingin.xhs" clickable="false" content-desc="视频  手工猫咪玩具 来自测试号 486赞" bounds="[15,242][533,772]">
          <node package="com.xingin.xhs" clickable="true" content-desc="" bounds="[15,242][533,772]">
            <node package="com.xingin.xhs" class="android.widget.TextView" text="测试号" bounds="[123,687][374,741]"/>
          </node>
        </node>
        <node package="com.xingin.xhs" clickable="false" content-desc="直播  夜间播客 来自主播号 99人" bounds="[547,242][1065,772]">
          <node package="com.xingin.xhs" clickable="true" content-desc="" bounds="[547,242][1065,772]"/>
        </node></node></hierarchy>""")
        self.assertEqual(visible_cards(wrapped_mix, skip_videos=True), [])
        self.assertEqual(len(visible_cards(wrapped_mix, skip_videos=False)), 1)
        self.assertTrue(AdbXiaohongshuSource._allowed_device_args(("shell", "uiautomator", "dump", "--compressed", REMOTE_UI_DUMP_PATH)))
        self.assertTrue(AdbXiaohongshuSource._allowed_device_args(("shell", "screenrecord", "--bit-rate", "3000000", "--time-limit", "15", REMOTE_VIDEO_CAPTURE_PATH)))
        self.assertTrue(AdbXiaohongshuSource._allowed_device_args(("pull", REMOTE_VIDEO_CAPTURE_PATH, "clip.mp4")))
        self.assertFalse(AdbXiaohongshuSource._allowed_device_args(("pull", REMOTE_VIDEO_CAPTURE_PATH, "../evil.mp4")))

        # Profile video branch honors human_account_name / video_reading_allowed(is_human_profile=...)
        with patch("xhs_video.config.load_video_config", return_value=VideoReadingConfig(enabled=True, diandian_enabled=True)), \
             patch("xhs_video.reader.read_video_post", AsyncMock(return_value={"status": "success", "source_id": "v1", "title": "猫咪散步", "video_reading": {"has_material": True}})):
            src = AdbXiaohongshuSource(command_runner=FakeAdb(battery="level: 100\nstatus: 5\nplugged: 2\n", dumps=[VIDEO_DETAIL_XML, VIDEO_DETAIL_XML]), sleeper=lambda _: asyncio.sleep(0))
            nav = ProfileNavigator(src, "dev-1")
            ok_res = await nav.read_article({"title": "猫咪散步", "author": "测试视频作者", "key": "k1"}, "tester-id", allow_video=True)
            self.assertEqual(ok_res["status"], "success")
            skip_res = await nav.read_article({"title": "猫咪散步", "author": "测试视频作者", "key": "k1"}, "tester-id", allow_video=False)
            self.assertEqual(skip_res["status"], "skipped_video")

    async def test_wander_content_dedupe_chat_reconcile_and_gallery_chunking(self):
        from xhs_actions import chat, chat_gallery, wander
        from wander_manager.node_execution_adapter import NodeExecutionStatus

        seen = [{
            "node_id": "n0",
            "execution_status": "succeeded",
            "source_payload": {
                "source_id": "card-fp-1",
                "note_author": "测试伙伴",
                "article_text": "视频标题\n第一段",
                "video_reading": {"video_identity": "vid-123"},
            },
        }]
        duplicate_payload = {
            "status": "success",
            "source_id": "card-fp-2",
            "title": "视频标题",
            "note_author": "测试伙伴",
            "article_text": "视频标题\n第一段",
            "content_summary": "摘要",
            "video_reading": {"video_identity": "vid-123", "has_material": True},
        }
        handler = SimpleNamespace(fetch_one_post=AsyncMock(return_value=duplicate_payload))
        store = Mock()
        store.get_run.return_value = {
            "run_id": "r1",
            "session_id": "s",
            "state": "active_wait",
            "trigger_reason": "chat_tool",
            "context_snapshot": {"phone_tasks": {"a1": {"spec": {"operation": "search", "query": "测试伙伴", "scope": "count", "count": 5, "goal_count": 5}}}},
        }
        res = await wander.read_node(store, {"activity_id": "a1", "run_id": "r1", "reason": "搜索作者"}, handler, seen, None, node_id="n1")
        self.assertEqual(res.status, NodeExecutionStatus.SKIPPED)
        self.assertEqual(res.error, "no_new_feed_cards")
        self.assertIn("video:vid-123", handler.fetch_one_post.await_args.kwargs["exclude_content_keys"])

        # chat.py allows reconcile during decide_after_read
        compiler = AsyncMock(side_effect=[
            SimpleNamespace(status="ok", parsed={"decide_after_read": True, "steps": [{"kind": "interactions", "params": {"action": "reconcile", "reply_id": "r1"}}, {"kind": "interactions", "params": {"action": "scan"}}]}),
            SimpleNamespace(status="ok", parsed={"steps": [], "answer": "已核验原回复并查收消息。"}),
        ])
        interactions_exec = AsyncMock(side_effect=[
            ToolResult(ToolStatus.SUCCESS, "已核验", extra_data={"xhs_interactions": {"status": "published"}}),
            ToolResult(ToolStatus.SUCCESS, "无新增", extra_data={"xhs_interactions": {"status": "observed", "items": []}}),
        ])
        with ExitStack() as stack:
            for label, value in [
                ("shared_state.get_wander_manager", Mock()),
                ("wander_manager.xhs_task_context.chat_context", AsyncMock()),
                ("wander_manager.xhs_task_context.task_messages", AsyncMock(return_value=[])),
                ("wander_manager.flash_structured.call_flash_json_detailed", compiler),
                ("xhs_actions.chat.get_request_identity", lambda: ("s", "m", "t")),
                ("xhs_actions.chat.latest_batch", lambda session, **kw: []),
                ("xhs_actions.chat.XiaohongshuInteractionsTool.execute", interactions_exec),
            ]:
                stack.enter_context(patch(label, value))
            chat_res = await chat.Xiaohongshu().execute("核验原回复并再查一遍新通知")
        self.assertEqual(chat_res.status, ToolStatus.SUCCESS, chat_res.content)

        # chat_gallery PNG compaction + 13-image chunked vision + secret-free warning log
        img = Image.effect_noise((350, 500), 80.0).convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        big_png = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        compacted = chat_gallery._compact_batch_images([(f"p{i}", big_png) for i in range(10)])
        self.assertTrue(all(url.startswith("data:image/jpeg;base64,") for _, url in compacted))

        pages_13 = [(f"image_{i}", f"data:image/png;base64,page{i}") for i in range(1, 14)]
        batch = [("n1", "第一篇", pages_13[:8]), ("n2", "第二篇", pages_13[8:])]
        vision_calls = []

        async def mock_vision(_messages, **kwargs):
            vision_calls.append(kwargs.get("image_batch"))
            return SimpleNamespace(status="ok", error="", http_status=200, parsed={"image_observations": [f"obs_{j}" for j in range(len(kwargs["image_batch"]))]})

        text_dec = AsyncMock(return_value=SimpleNamespace(status="ok", error="", parsed={"steps": [], "answer": "全部读完啦"}))
        recorded = []
        with patch("api_sources.main_selection.main_source", AsyncMock(return_value=({"model": {}}, {"timeout_seconds": 180}))), \
             patch("api_sources.runner.run_structured_once", AsyncMock(side_effect=mock_vision)), \
             patch("xhs_actions.chat_gallery.text_decision", text_dec):
            dec_res = await chat_gallery.decide([{"role": "system", "content": "sys"}], batch, SimpleNamespace(record_xhs_page_reading=lambda nid, obs: recorded.append((nid, obs))))
        self.assertEqual([len(c) for c in vision_calls], [10, 3])
        self.assertEqual(len(dec_res.parsed["image_observations"]), 13)

        secret_b64 = "TOPSECRETPIXELDATA"
        failed = SimpleNamespace(status="http_error", error="request_format_error", http_status=400, duration_ms=512)
        src = {"station": {"id": "public-station"}, "model": {"model": "gpt-4o"}}
        with self.assertLogs("xhs_actions.chat_gallery", level="WARNING") as captured, \
             patch("api_sources.main_selection.main_source", AsyncMock(return_value=(src, {"selection": "main", "timeout_seconds": 180}))), \
             patch("api_sources.runner.run_structured_once", AsyncMock(return_value=failed)):
            with self.assertRaisesRegex(ValueError, "gallery_model_unavailable"):
                await chat_gallery.decide([{"role": "system", "content": "sys"}], [("node-1", "标题", [("image_1", f"data:image/png;base64,{secret_b64}")])], SimpleNamespace(record_xhs_page_reading=Mock()))
        self.assertNotIn(secret_b64, "\n".join(captured.output))

    async def test_profile_video_author_mismatch_and_tolerant_missing_author(self):
        detail_other = VIDEO_DETAIL_XML.replace('text="测试视频作者"', 'text="另一位作者"')
        detail_equiv = VIDEO_DETAIL_XML.replace('text="测试视频作者"', 'text="测试作者&amp;A"')
        detail_blank_author = VIDEO_DETAIL_XML.replace('text="测试视频作者"', 'text="   "')

        runner = FakeAdb(
            battery="level: 100\nstatus: 5\nplugged: 2\n",
            dumps=[detail_other, detail_equiv, detail_blank_author],
        )
        src = AdbXiaohongshuSource(command_runner=runner, sleeper=lambda _: asyncio.sleep(0))
        nav = ProfileNavigator(src, "dev-1")
        reader_mock = AsyncMock(return_value={"status": "success", "source_id": "v1", "title": "猫咪散步", "video_reading": {"has_material": True}})

        with patch("xhs_video.reader.read_video_post", reader_mock):
            mismatch = await nav.read_article(
                {"title": "猫咪散步", "author": "测试视频作者", "key": "k-mismatch"},
                "tester-id",
                allow_video=True,
                video_cfg=VideoReadingConfig(enabled=True, diandian_enabled=True),
            )
            self.assertEqual(mismatch["status"], "article_author_unconfirmed")
            reader_mock.assert_not_awaited()
            self.assertTrue(any(call[-2:] == ("keyevent", "KEYCODE_BACK") for call in runner.calls))

            equiv = await nav.read_article(
                {"title": "猫咪散步", "author": "测试作者＆A", "key": "k-equiv"},
                "tester-id",
                allow_video=True,
                video_cfg=VideoReadingConfig(enabled=True, diandian_enabled=True),
            )
            self.assertEqual(equiv["status"], "success")
            self.assertEqual(reader_mock.await_count, 1)

            blank = await nav.read_article(
                {"title": "猫咪散步", "author": "测试视频作者", "key": "k-blank"},
                "tester-id",
                allow_video=True,
                video_cfg=VideoReadingConfig(enabled=True, diandian_enabled=True),
            )
            self.assertEqual(blank["status"], "success")
            self.assertEqual(reader_mock.await_count, 2)

    async def test_dual_channel_partial_cache_backfills_only_failed_channel(self):
        cfg = VideoReadingConfig(
            enabled=True,
            frames_enabled=True,
            frame_preset="economy",
            audio_analysis_enabled=False,
            diandian_enabled=True,
        )
        detail_snap = parse_ui_dump(VIDEO_DETAIL_XML)
        card = SimpleNamespace(text="测试视频作者 18", fingerprint="fp-backfill")
        fake_frame = {
            "label": "video_frame_1_0s",
            "page": 1,
            "timestamp_seconds": 0.0,
            "mime_type": "image/jpeg",
            "screenshot_base64": "AQID",
            "screenshot_sha256": "deadbeef",
            "screenshot_bytes": 3,
        }

        class PartialRecoverySource(AdbXiaohongshuSource):
            def __init__(self, *, frame_outcomes):
                super().__init__(
                    command_runner=FakeAdb(
                        battery="level: 100\nstatus: 5\nplugged: 2\n",
                        dumps=[VIDEO_DETAIL_XML] * 12,
                    ),
                    lease_manager=DeviceLeaseManager(memory_only=True),
                    sleeper=lambda _: asyncio.sleep(0),
                )
                self.frame_outcomes = list(frame_outcomes)
                self.clip_attempts = 0

            async def record_video_with_scrcpy(self, serial, duration_seconds, local_path, *, include_audio=True):
                return False, "scrcpy_not_installed"

            async def record_video_clip(self, serial, duration_seconds, local_path):
                self.clip_attempts += 1
                ok = self.frame_outcomes.pop(0)
                if ok:
                    Path(local_path).write_bytes(b"clip-bytes")
                    return True, ""
                return False, "screenrecord_failed"

            async def capture_video_screenshots(self, serial, *, target_frames, duration_seconds, max_duration_seconds):
                return []

        with tempfile.TemporaryDirectory() as tmp:
            # Case A: Diandian succeeds first while keyframes fail -> 2nd read backfills keyframes without re-running Diandian.
            store_a = XhsVideoStore(Path(tmp) / "case_a.db")
            src_a = PartialRecoverySource(frame_outcomes=[False, True])
            dd_a = AsyncMock(return_value={"status": "ok", "summary": "已成功点点摘要", "source_note": DIANDIAN_SOURCE_TAG, "error": ""})
            with patch("xhs_video.reader.query_diandian_summary", dd_a), \
                 patch("xhs_video.reader.extract_keyframes", return_value={"frames": [fake_frame], "sampled_range_seconds": [0.0, 12.0], "duration_seconds": 12.0}):
                res1 = await read_video_post(src_a, "dev-1", detail_snap, card=card, profile_id="tester-id", cfg=cfg, store=store_a, work_dir=tmp)
                self.assertEqual(res1["status"], "success")
                self.assertEqual(res1["video_reading"]["channels_used"], ["diandian_summary"])
                self.assertFalse(res1.get("frames"))

                res2 = await read_video_post(src_a, "dev-1", detail_snap, card=card, profile_id="tester-id", cfg=cfg, store=store_a, work_dir=tmp)
                self.assertEqual(res2["status"], "success")
                self.assertEqual(dd_a.await_count, 1)
                self.assertEqual(src_a.clip_attempts, 2)
                self.assertEqual(res2["video_reading"]["channels_used"], ["local_keyframes", "diandian_summary"])
                self.assertEqual(res2["video_reading"]["diandian_summary"], "已成功点点摘要")
                self.assertEqual(len(res2["frames"]), 1)
                self.assertFalse(res2["video_reading"]["cache_hit"])

                res3 = await read_video_post(src_a, "dev-1", detail_snap, card=card, profile_id="tester-id", cfg=cfg, store=store_a, work_dir=tmp)
                self.assertTrue(res3["video_reading"]["cache_hit"])
                self.assertEqual(dd_a.await_count, 1)
                self.assertEqual(src_a.clip_attempts, 2)

            # Case B: Keyframes succeed first while Diandian fails -> 2nd read backfills Diandian without re-capturing frames.
            store_b = XhsVideoStore(Path(tmp) / "case_b.db")
            src_b = PartialRecoverySource(frame_outcomes=[True])
            dd_b = AsyncMock(side_effect=[
                {"status": "failed", "summary": "", "source_note": "", "error": "diandian_timeout"},
                {"status": "ok", "summary": "补全点点摘要", "source_note": DIANDIAN_SOURCE_TAG, "error": ""},
            ])
            with patch("xhs_video.reader.query_diandian_summary", dd_b), \
                 patch("xhs_video.reader.extract_keyframes", return_value={"frames": [fake_frame], "sampled_range_seconds": [0.0, 12.0], "duration_seconds": 12.0}):
                b1 = await read_video_post(src_b, "dev-1", detail_snap, card=card, profile_id="tester-id", cfg=cfg, store=store_b, work_dir=tmp)
                self.assertEqual(b1["status"], "success")
                self.assertEqual(b1["video_reading"]["channels_used"], ["local_keyframes"])

                b2 = await read_video_post(src_b, "dev-1", detail_snap, card=card, profile_id="tester-id", cfg=cfg, store=store_b, work_dir=tmp)
                self.assertEqual(b2["status"], "success")
                self.assertEqual(src_b.clip_attempts, 1)
                self.assertEqual(dd_b.await_count, 2)
                self.assertEqual(b2["video_reading"]["channels_used"], ["local_keyframes", "diandian_summary"])
                self.assertEqual(b2["video_reading"]["diandian_summary"], "补全点点摘要")
                self.assertEqual(len(b2["frames"]), 1)

                b3 = await read_video_post(src_b, "dev-1", detail_snap, card=card, profile_id="tester-id", cfg=cfg, store=store_b, work_dir=tmp)
                self.assertTrue(b3["video_reading"]["cache_hit"])
                self.assertEqual(src_b.clip_attempts, 1)
                self.assertEqual(dd_b.await_count, 2)
