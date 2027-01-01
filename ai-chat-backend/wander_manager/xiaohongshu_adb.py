"""Bounded, read-only Xiaohongshu acquisition through a dedicated ADB phone.

The phone is treated as a small body for the ``browse_xiaohongshu`` event.  A
single node may wake the phone, open the official app, choose one visible feed
card, open it, and take a bounded number of screenshots/UI dumps.  This module
deliberately exposes no generic shell entry point: every command is assembled
from a fixed allow-list below.

The source returns screen material only.  It never reads cookies or private
app storage and never invokes interaction controls such as like, collect,
follow, comment, publish, or share.  ADB serials are internal routing data and
are never included in result dictionaries or logs.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import inspect
import io
import logging
import os
import random
import re
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Sequence
from urllib.parse import quote

from android_device_gateway.gateway import DeviceLeaseManager, is_ui_dump_failed


logger = logging.getLogger(__name__)

XIAOHONGSHU_PACKAGE = "com.xingin.xhs"
# The installed app's launcher resolver currently maps MAIN/LAUNCHER to this
# exported activity. Keeping the component fixed avoids the OEM-specific
# ``am start -p`` resolver path, which reports a false "unable to resolve"
# result on the dedicated phone.
XIAOHONGSHU_LAUNCH_ACTIVITY = ".index.v2.IndexActivityV2"
XHS_DEEP_LINK_SCHEME = "xhsdiscover"
REMOTE_UI_DUMP_PATH = "/sdcard/mirrow_xhs_ui.xml"
REMOTE_VIDEO_CAPTURE_PATH = "/data/local/tmp/mirrow_xhs_video.mp4"

# The source is intentionally conservative.  A single call is enough for a
# node, and a tiny wait gives the app time to draw without keeping the display
# awake or creating a retry loop.
# UIAutomator on the dedicated OEM phone can take a little over eight seconds
# while XHS redraws a search/detail page.  Keep the command bounded, but leave
# enough headroom for one truthful read instead of turning a healthy device
# into a false ``ui_dump_failed`` result.
DEFAULT_COMMAND_TIMEOUT_SECONDS = 15.0
DEFAULT_LAUNCH_WAIT_SECONDS = 1.2
DEFAULT_POST_WAIT_SECONDS = 1.4
DEFAULT_MAX_SWIPES = 1
DEFAULT_MIN_DETAIL_TEXT = 80


@dataclass(frozen=True)
class AdbCommandResult:
    """Small subprocess result contract used by the source and its tests."""

    returncode: int = 0
    stdout: str | bytes = ""
    stderr: str | bytes = ""


CommandRunner = Callable[[Sequence[str], float], Any]


@dataclass(frozen=True)
class BatterySnapshot:
    level: int | None
    status: int | None
    plugged: int | None
    charging: bool

    def to_dict(self) -> dict[str, Any]:
        # Do not include the raw dumpsys text: OEM dumps often contain
        # identifiers unrelated to the battery state.
        return {
            "level": self.level,
            "status": self.status,
            "plugged": self.plugged,
            "charging": self.charging,
        }


@dataclass(frozen=True)
class UiCard:
    """A visible, bounded tap target derived from the UI hierarchy."""

    text: str
    bounds: tuple[int, int, int, int]
    resource_id: str = ""

    @property
    def center(self) -> tuple[int, int]:
        x1, y1, x2, y2 = self.bounds
        return ((x1 + x2) // 2, (y1 + y2) // 2)

    @property
    def fingerprint(self) -> str:
        raw = f"{self.text}|{self.bounds[0]},{self.bounds[1]},{self.bounds[2]},{self.bounds[3]}"
        return hashlib.sha256(raw.encode("utf-8", "ignore")).hexdigest()[:24]


@dataclass
class UiSnapshot:
    root: ET.Element | None
    text: str
    packages: frozenset[str] = frozenset()
    width: int = 1080
    height: int = 2290
    raw_xml: str = ""

    @property
    def available(self) -> bool:
        return self.root is not None


@dataclass
class AdbSourceResult:
    """Acquisition result consumed by :mod:`xiaohongshu_handler`."""

    status: str
    source_id: str = ""
    source_url: str = ""
    query: str = ""
    title: str = ""
    ui_text: str = ""
    screenshot_base64: str = ""
    screenshot_sha256: str = ""
    screenshot_bytes: int = 0
    swipe_count: int = 0
    battery: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self, *, include_screenshot: bool = False) -> dict[str, Any]:
        result = {
            "status": self.status,
            "source_id": self.source_id,
            "source_url": self.source_url,
            "query": self.query,
            "title": self.title,
            "ui_text": self.ui_text,
            "screenshot_sha256": self.screenshot_sha256,
            "screenshot_bytes": self.screenshot_bytes,
            "screenshot_captured": bool(self.screenshot_base64),
            "swipe_count": self.swipe_count,
            "battery": dict(self.battery),
            "error": self.error,
        }
        if self.details:
            result["details"] = dict(self.details)
        # The screenshot is only for the immediate vision call.  Callers must
        # opt in explicitly; normal event persistence never stores it.
        if include_screenshot and self.screenshot_base64:
            result["screenshot_base64"] = self.screenshot_base64
        return result


def _default_runner(argv: Sequence[str], timeout_seconds: float) -> AdbCommandResult:
    """Run one fixed argv vector without invoking a shell."""

    completed = subprocess.run(
        list(argv),
        capture_output=True,
        check=False,
        timeout=max(1.0, float(timeout_seconds)),
        shell=False,
    )
    return AdbCommandResult(
        returncode=int(completed.returncode),
        stdout=completed.stdout or b"",
        stderr=completed.stderr or b"",
    )


def _text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value or "")


def _first_int(pattern: str, value: str) -> int | None:
    match = re.search(pattern, value, flags=re.IGNORECASE | re.MULTILINE)
    if not match:
        return None
    try:
        return int(match.group(1))
    except (TypeError, ValueError):
        return None


def parse_battery_dump(raw: str) -> BatterySnapshot:
    """Parse the stable battery fields emitted by Android ``dumpsys battery``."""

    level = _first_int(r"^\s*(?:level|mLevel)\s*[:=]\s*(\d+)", raw)
    status = _first_int(r"^\s*(?:status|mStatus)\s*[:=]\s*(\d+)", raw)
    plugged = _first_int(r"^\s*(?:plugged|mPlugged)\s*[:=]\s*(\d+)", raw)

    true_power_fields = {
        name
        for name, value in re.findall(
            r"^\s*(AC powered|USB powered|Wireless powered)\s*:\s*(true|false)",
            raw,
            flags=re.IGNORECASE | re.MULTILINE,
        )
        if value.lower() == "true"
    }
    charging = bool(true_power_fields) or (plugged is not None and plugged > 0)
    # Android BatteryManager: CHARGING=2, FULL=5.  Some OEM builds omit
    # ``plugged`` while still reporting a charging/full status.
    if status in {2, 5}:
        charging = True
    return BatterySnapshot(level=level, status=status, plugged=plugged, charging=charging)


def _parse_bounds(value: str) -> tuple[int, int, int, int] | None:
    match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", value.strip())
    if not match:
        return None
    try:
        x1, y1, x2, y2 = (int(group) for group in match.groups())
    except ValueError:
        return None
    if x2 <= x1 or y2 <= y1:
        return None
    return x1, y1, x2, y2


def _normalize_ui_text(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _iter_elements(root: ET.Element) -> Iterable[ET.Element]:
    yield root
    yield from root.iter()


def _element_text(element: ET.Element, cap: int = 220) -> str:
    pieces: list[str] = []
    for child in element.iter():
        for key in ("text", "content-desc"):
            value = _normalize_ui_text(child.attrib.get(key, ""))
            if value and value not in pieces:
                pieces.append(value)
                if sum(len(item) for item in pieces) >= cap:
                    break
        if sum(len(item) for item in pieces) >= cap:
            break
    return _normalize_ui_text(" ".join(pieces))[:cap]


def parse_ui_dump(raw_xml: str) -> UiSnapshot:
    """Parse a UIAutomator dump into capped text and a safe XML tree."""

    if not raw_xml or "<hierarchy" not in raw_xml:
        return UiSnapshot(root=None, text="", raw_xml="")
    try:
        root = ET.fromstring(raw_xml)
    except (ET.ParseError, ValueError):
        return UiSnapshot(root=None, text="", raw_xml="")

    from xhs_interactions.unread import observe_labels
    observe_labels(n.get('content-desc', '') for n in root.iter('node') if n.get('package') == XIAOHONGSHU_PACKAGE)
    values: list[str] = []
    packages: set[str] = set()
    for element in root.iter():
        package = _normalize_ui_text(element.attrib.get("package", ""))
        if package:
            packages.add(package)
        for key in ("text", "content-desc"):
            value = _normalize_ui_text(element.attrib.get(key, ""))
            if value and value not in values:
                values.append(value)
    text = " ".join(values)
    # The hierarchy root normally carries the real display bounds.
    root_bounds = _parse_bounds(root.attrib.get("bounds", ""))
    width, height = (root_bounds[2], root_bounds[3]) if root_bounds else (1080, 2290)
    return UiSnapshot(
        root=root,
        text=text[:8000],
        packages=frozenset(packages),
        width=max(1, width),
        height=max(1, height),
        raw_xml=raw_xml,
    )


_VIDEO_DESC_PREFIX_RE = re.compile(r"^(?:置顶[\s,，]+)?(?:视频|直播)(?:[\s,，]|$)")
_VIDEO_DURATION_RE = re.compile(r"(?:0?\d|[1-5]\d):[0-5]\d")
_VIDEO_BADGE_DESCS = frozenset({"视频", "视频播放", "播放", "直播", "直播中"})
_VIDEO_RESOURCE_TOKENS = (
    "video", "play_icon", "playicon", "live_icon", "liveicon",
    "live_tag", "livetag", "live_badge",
)
_LIVE_DESC_PREFIX_RE = re.compile(r"^(?:置顶[\s,，]+)?直播(?:[\s,，]|$)")
_LIVE_BADGE_DESCS = frozenset({"直播", "直播中"})
_LIVE_RESOURCE_TOKENS = ("live_icon", "liveicon", "live_tag", "livetag", "live_badge")


def _same_bounds_parent_desc(element: ET.Element, parent: ET.Element | None) -> str:
    if parent is None:
        return ""
    eb = _parse_bounds(element.attrib.get("bounds", ""))
    pb = _parse_bounds(parent.attrib.get("bounds", ""))
    if eb is None or pb != eb:
        return ""
    return (parent.attrib.get("content-desc") or "").strip()


def is_live_card(element: ET.Element, *, parent: ET.Element | None = None) -> bool:
    """Return True for structural XHS livestream card markers."""
    desc = (element.attrib.get("content-desc") or "").strip()
    if desc and _LIVE_DESC_PREFIX_RE.match(desc):
        return True
    p_desc = _same_bounds_parent_desc(element, parent)
    if p_desc and _LIVE_DESC_PREFIX_RE.match(p_desc):
        return True
    for child in element.iter():
        if child is element:
            continue
        child_desc = (child.attrib.get("content-desc") or "").strip()
        child_text = (child.attrib.get("text") or "").strip()
        if child_desc in _LIVE_BADGE_DESCS or child_text in _LIVE_BADGE_DESCS:
            return True
        res_tail = (child.attrib.get("resource-id") or "").strip().lower().rsplit("/", 1)[-1]
        if res_tail and any(token in res_tail for token in _LIVE_RESOURCE_TOKENS):
            return True
    return False


def is_video_card(element: ET.Element, *, parent: ET.Element | None = None) -> bool:
    """Return True only for native structural XHS video/live card markers.

    Checks leading card type tags (``视频,...`` / ``直播,...``) on the card
    or its same-bounds wrapper and child badge/icon/duration nodes while leaving
    graphic posts whose titles merely mention the word ``视频`` untouched.
    """

    desc = (element.attrib.get("content-desc") or "").strip()
    if desc and _VIDEO_DESC_PREFIX_RE.match(desc):
        return True
    p_desc = _same_bounds_parent_desc(element, parent)
    if p_desc and _VIDEO_DESC_PREFIX_RE.match(p_desc):
        return True
    for child in element.iter():
        if child is element:
            continue
        child_desc = (child.attrib.get("content-desc") or "").strip()
        child_text = (child.attrib.get("text") or "").strip()
        if child_desc in _VIDEO_BADGE_DESCS or child_text in {"直播中"}:
            return True
        res_tail = (child.attrib.get("resource-id") or "").strip().lower().rsplit("/", 1)[-1]
        if res_tail and any(token in res_tail for token in _VIDEO_RESOURCE_TOKENS):
            return True
        if (
            (child.attrib.get("class") or "").strip() == "android.widget.TextView"
            and child.attrib.get("clickable", "false").lower() != "true"
            and len(child) == 0
            and child_text
            and _VIDEO_DURATION_RE.fullmatch(child_text)
        ):
            return True
    return False


def visible_cards(snapshot: UiSnapshot, *, skip_videos: bool = True) -> list[UiCard]:
    """Return conservative, visible, clickable feed candidates.

    XHS resource IDs are frequently obfuscated and vary by release.  Bounds,
    package, clickability and the presence of readable text are the stable
    evidence available to a UI-only adapter.  A card covering almost the whole
    screen is rejected so a modal/root container can never be tapped by this
    method.
    """

    if snapshot.root is None:
        return []
    screen_area = max(1, snapshot.width * snapshot.height)
    navigation_words = {
        "首页", "发现", "消息", "我", "搜索", "首页推荐", "关注", "通知",
        "登录", "登陆", "发布", "拍摄", "返回", "关闭", "取消", "确定",
        # Search/filter tabs and sort chips are clickable on current XHS
        # builds, but they are navigation controls rather than post cards.
        "全部", "用户", "商品", "图片", "视频", "地点", "综合", "店铺",
        "秋上新", "直播", "销量", "价格升序", "价格降序", "筛选",
    }
    cards: list[UiCard] = []
    seen_bounds: set[tuple[int, int, int, int]] = set()
    parents: dict[int, ET.Element] = {}
    for parent in snapshot.root.iter():
        for child in list(parent):
            parents[id(child)] = parent
    for element in snapshot.root.iter():
        if element.attrib.get("package") not in {"", XIAOHONGSHU_PACKAGE}:
            continue
        if element.attrib.get("clickable", "false").lower() != "true":
            continue
        bounds = _parse_bounds(element.attrib.get("bounds", ""))
        if bounds is None:
            continue
        x1, y1, x2, y2 = bounds
        area = (x2 - x1) * (y2 - y1)
        if area < 12_000 or area > screen_area * 0.86:
            continue
        # The masonry feed can render a real card down to the top edge of the
        # bottom navigation bar.  Exclude controls that start inside that
        # bar, while retaining a card whose safe tap center is still in the
        # content area; rejecting the whole last row makes a three-post batch
        # report ``no_new_feed_cards`` on an otherwise populated feed.
        if y1 < 120 or y1 >= snapshot.height - 120:
            continue
        # Search suggestions/tabs are short horizontal chips (typically
        # 132px high on the phone) and their labels are dynamic, so a fixed
        # vocabulary cannot safely identify all of them.  Real feed cards
        # occupy a substantially taller bounded region.
        if (y2 - y1) < 220:
            continue
        # A seller/avatar button is often a nested clickable child of the
        # actual post card.  Prefer the outer card so a random browse node
        # cannot accidentally navigate to a seller/profile target.
        ancestor = parents.get(id(element))
        nested_in_card = False
        while ancestor is not None:
            if ancestor.attrib.get("package") in {"", XIAOHONGSHU_PACKAGE} \
                    and ancestor.attrib.get("clickable", "false").lower() == "true":
                ancestor_bounds = _parse_bounds(ancestor.attrib.get("bounds", ""))
                if ancestor_bounds is not None:
                    ancestor_area = (ancestor_bounds[2] - ancestor_bounds[0]) * (ancestor_bounds[3] - ancestor_bounds[1])
                    if ancestor_area > area:
                        nested_in_card = True
                        break
            ancestor = parents.get(id(ancestor))
        if nested_in_card:
            continue
        text = _element_text(element)
        if not text:
            continue
        words = set(text.split())
        if text in navigation_words or (words and words.issubset(navigation_words)):
            continue
        if any(marker in text for marker in ("验证码", "安全验证", "账号异常", "风控")):
            continue
        parent_el = parents.get(id(element))
        if is_live_card(element, parent=parent_el):
            continue
        if skip_videos and is_video_card(element, parent=parent_el):
            continue
        if bounds in seen_bounds:
            continue
        seen_bounds.add(bounds)
        cards.append(UiCard(
            text=text,
            bounds=bounds,
            resource_id=element.attrib.get("resource-id", ""),
        ))
    return cards


def _scaled_swipe(
    width: int, height: int, x1: int, y1: int, x2: int, y2: int, duration: int
) -> tuple[str, str, str, str, str, str, str]:
    """Scale 1080x2290 swipe coordinates proportionally to the live display bounds."""
    w = max(1, int(width or 1080))
    h = max(1, int(height or 2290))
    if (w, h) == (1080, 2290):
        return ("shell", "input", "swipe", str(x1), str(y1), str(x2), str(y2), str(duration))
    sx1 = max(0, min(2160, round(x1 * w / 1080)))
    sy1 = max(0, min(4320, round(y1 * h / 2290)))
    sx2 = max(0, min(2160, round(x2 * w / 1080)))
    sy2 = max(0, min(4320, round(y2 * h / 2290)))
    if x1 == x2:
        sx2 = sx1
    if y1 == y2:
        sy2 = sy1
    return ("shell", "input", "swipe", str(sx1), str(sy1), str(sx2), str(sy2), str(duration))


def _screen_dedupe_digest(raw: bytes) -> str:
    """Hash stable content region on PNG screenshots (ignoring status/nav bars)."""
    if not raw:
        return ""
    if raw.startswith(b"\x89PNG"):
        try:
            from PIL import Image

            with Image.open(io.BytesIO(raw)) as img:
                w, h = img.size
                if w >= 20 and h >= 50:
                    crop = img.crop((0, int(h * 0.08), w, int(h * 0.92))).convert("RGB")
                    return hashlib.sha256(crop.tobytes()).hexdigest()
        except Exception:
            pass
    return hashlib.sha256(raw).hexdigest()


class AdbXiaohongshuSource:
    """A single bounded read-only browsing session on one USB ADB device."""

    def __init__(
        self,
        *,
        serial: str | None = None,
        command_runner: CommandRunner | None = None,
        randomizer: random.Random | Any | None = None,
        sleeper: Callable[[float], Awaitable[Any]] | None = None,
        command_timeout_seconds: float = DEFAULT_COMMAND_TIMEOUT_SECONDS,
        launch_wait_seconds: float = DEFAULT_LAUNCH_WAIT_SECONDS,
        post_wait_seconds: float = DEFAULT_POST_WAIT_SECONDS,
        max_swipes: int = DEFAULT_MAX_SWIPES,
        min_detail_text: int = DEFAULT_MIN_DETAIL_TEXT,
        lease_manager: DeviceLeaseManager | None = None,
    ) -> None:
        configured = serial if serial is not None else os.getenv("MIRROW_XHS_ADB_SERIAL", "")
        # A configured serial is accepted only as an opaque routing token.  It
        # is never copied into a result or logger message.
        self._configured_serial = str(configured or "").strip()
        self._runner = command_runner or _default_runner
        self._random = randomizer or random.SystemRandom()
        self._sleeper = sleeper or asyncio.sleep
        self.command_timeout_seconds = max(1.0, float(command_timeout_seconds))
        self.launch_wait_seconds = max(0.0, float(launch_wait_seconds))
        self.post_wait_seconds = max(0.0, float(post_wait_seconds))
        self.max_swipes = max(0, min(int(max_swipes), 2))
        self.min_detail_text = max(0, int(min_detail_text))
        self.lease_manager = lease_manager or DeviceLeaseManager(device_key="dedicated_android_phone")
        self._screenrecord_unavailable = False

    async def fetch_one(
        self,
        *,
        query: str = "",
        exclude_ids: set[str] | None = None,
        exclude_content_keys: set[str] | None = None,
    ) -> dict[str, Any]:
        lease = await self.lease_manager.acquire_async("xhs_browse", timeout=0)
        try:
            return await self._fetch_one(
                query=query,
                exclude_ids=exclude_ids,
                exclude_content_keys=exclude_content_keys,
            )
        finally:
            lease.release()

    async def fetch_task(self, *, task: dict, cursor: dict | None = None,
                         exclude_ids: set[str] | None = None,
                         exclude_content_keys: set[str] | None = None) -> dict[str, Any]:
        if task['operation'] == 'profile':
            from .xhs_profile_navigation import fetch_profile
            return await fetch_profile(self, task, cursor or {})
        if task['operation'] == 'favorites':
            from xhs_actions.favorites import fetch_saved_post
            return await fetch_saved_post(self, task['query'], set(exclude_ids or ()))
        return await self.fetch_one(
            query=task['query'] if task['operation'] == 'search' else '',
            exclude_ids=exclude_ids,
            exclude_content_keys=exclude_content_keys,
        )

    async def _fetch_one(
        self,
        *,
        query: str = "",
        exclude_ids: set[str] | None = None,
        exclude_content_keys: set[str] | None = None,
    ) -> dict[str, Any]:
        """Open the feed/search page, read one visible post, and return material."""

        serial, device_status = await self._select_device()
        if not serial:
            return AdbSourceResult(status=device_status, error=device_status).to_dict()

        battery = await self._read_battery(serial)
        if battery is None:
            return AdbSourceResult(status="battery_unavailable", error="battery_unavailable").to_dict()
        if battery.level is None:
            return AdbSourceResult(
                status="battery_unavailable", battery=battery.to_dict(), error="battery_level_unknown"
            ).to_dict()
        # Explicit user requirement: below 20% and not charging means a
        # truthful skip, and crucially no wake/input action is issued.
        if battery.level < 20 and not battery.charging:
            return AdbSourceResult(
                status="battery_low", battery=battery.to_dict(), error="battery_below_20_not_charging"
            ).to_dict()

        state = await self._device_state(serial)
        if state != "device":
            return AdbSourceResult(
                status="device_disconnected", battery=battery.to_dict(), error="device_not_ready"
            ).to_dict()

        wake_status = await self._wake_and_unlock(serial)
        if wake_status != "ok":
            return AdbSourceResult(
                status=wake_status, battery=battery.to_dict(), error=wake_status
            ).to_dict()

        cleaned_query = _normalize_ui_text(query)[:80]
        launch_uri = ""
        if cleaned_query:
            launch_uri = (
                f"{XHS_DEEP_LINK_SCHEME}://search/result?keyword="
                f"{quote(cleaned_query, safe='')}"
            )
            launch_args = (
                "shell", "am", "start", "-W", "-a", "android.intent.action.VIEW",
                "-d", launch_uri, "-p", XIAOHONGSHU_PACKAGE,
            )
        else:
            launch_args = (
                "shell", "am", "start", "-W", "-a", "android.intent.action.MAIN",
                "-c", "android.intent.category.LAUNCHER", "-n",
                f"{XIAOHONGSHU_PACKAGE}/{XIAOHONGSHU_LAUNCH_ACTIVITY}",
            )
        launched = await self._run_device(serial, *launch_args)
        if launched is None or launched.returncode != 0:
            return AdbSourceResult(
                status="app_launch_failed", query=cleaned_query,
                source_url=launch_uri, battery=battery.to_dict(), error="app_launch_failed"
            ).to_dict()

        await self._sleeper(self.launch_wait_seconds)
        feed_snapshot = await self._dump_ui(serial)
        if _is_usb_connection_panel(feed_snapshot):
            # This dedicated OEM phone opens Android's USB-mode panel after a
            # fresh cable/ADB connection.  It is a known system overlay, not
            # XHS content: dismiss it with one bounded Back, then inspect the
            # real app hierarchy.  Every other SystemUI surface remains a
            # truthful popup blocker.
            dismissed = await self._run_device(
                serial, "shell", "input", "keyevent", "KEYCODE_BACK"
            )
            if dismissed is not None and dismissed.returncode == 0:
                await self._sleeper(self.post_wait_seconds)
                feed_snapshot = await self._dump_ui(serial)
        guard = self._guard_snapshot(feed_snapshot)
        if guard:
            return AdbSourceResult(
                status=guard, query=cleaned_query, source_url=launch_uri,
                battery=battery.to_dict(), ui_text=feed_snapshot.text,
                error=guard,
            ).to_dict()

        vision_attempted = False
        from behavior_scheduler.execution_context import emit_tool_progress
        await emit_tool_progress('正在打开小红书列表…')
        if not cleaned_query:
            from .xhs_feed_navigation import enter_recommend
            try:
                feed_snapshot = await enter_recommend(self, serial, feed_snapshot)
            except ValueError as exc:
                vision_attempted = True
                recovered = await self._vision_recover_read_navigation(serial, await self._dump_ui(serial))
                if recovered is None:
                    return AdbSourceResult(status=str(exc), error=str(exc), battery=battery.to_dict()).to_dict()
                try:
                    feed_snapshot = await enter_recommend(self,serial,recovered)
                except ValueError:
                    return AdbSourceResult(status=str(exc),error=str(exc)).to_dict()
        from .xhs_readable_post import open_readable_post, readable_note, video_detail
        from xhs_video.config import load_video_config, video_reading_allowed

        video_cfg = load_video_config()
        allow_videos = video_reading_allowed(video_cfg, is_human_profile=False)
        skip_videos = not allow_videos

        cards = visible_cards(feed_snapshot, skip_videos=skip_videos)
        # If the live feed screen shows cards that were all filtered out as
        # videos/livestreams, scroll down once for graphic posts instead of
        # mistaking the list for a stray detail page or empty feed.
        raw_cards = [] if cards or not skip_videos else visible_cards(feed_snapshot, skip_videos=False)
        if not cards and raw_cards:
            scrolled = await self._run_device(
                serial, *_scaled_swipe(feed_snapshot.width, feed_snapshot.height, 540, 1900, 540, 700, 280)
            )
            if scrolled is not None and scrolled.returncode == 0:
                await self._sleeper(self.post_wait_seconds)
                feed_snapshot = await self._dump_ui(serial)
                guard = self._guard_snapshot(feed_snapshot)
                if guard:
                    return AdbSourceResult(
                        status=guard, query=cleaned_query, source_url=launch_uri,
                        battery=battery.to_dict(), ui_text=feed_snapshot.text,
                        error=guard,
                    ).to_dict()
                cards = visible_cards(feed_snapshot, skip_videos=skip_videos)
            if not cards:
                skipped_count = len({c.fingerprint for c in raw_cards} | {c.fingerprint for c in visible_cards(feed_snapshot, skip_videos=False)})
                return AdbSourceResult(
                    status="no_readable_image_posts", query=cleaned_query, source_url=launch_uri,
                    battery=battery.to_dict(), ui_text=feed_snapshot.text,
                    error="no_readable_image_posts",
                    details={"skipped_video_count": skipped_count},
                ).to_dict()

        # A dedicated phone can retain the last opened post when the process
        # is resumed. Treat that detail screen as a navigation state, not as
        # an absent feed: one fixed Back returns to the list underneath it.
        # There is deliberately no retry loop; if the recovered hierarchy is
        # still not a feed/search page, the caller receives a specific barrier.
        recovered_from_detail = False
        if not cards and _looks_like_detail(feed_snapshot):
            recovered_from_detail = True
            restored = await self._run_device(
                serial, "shell", "input", "keyevent", "KEYCODE_BACK"
            )
            if restored is not None and restored.returncode == 0:
                await self._sleeper(self.post_wait_seconds)
                feed_snapshot = await self._dump_ui(serial)
                guard = self._guard_snapshot(feed_snapshot)
                if guard:
                    return AdbSourceResult(
                        status=guard, query=cleaned_query, source_url=launch_uri,
                        battery=battery.to_dict(), ui_text=feed_snapshot.text,
                        error=guard,
                        details={"feed_recovery": "detail_back"},
                    ).to_dict()
                cards = visible_cards(feed_snapshot, skip_videos=skip_videos)
        if not cards and not vision_attempted and not cleaned_query:
            recovered = await self._vision_recover_read_navigation(serial, feed_snapshot)
            if recovered is not None:
                try:
                    feed_snapshot = await enter_recommend(self,serial,recovered)
                    cards = visible_cards(feed_snapshot, skip_videos=skip_videos)
                except ValueError:
                    cards = []
        if not cards:
            fallback_raw = visible_cards(feed_snapshot, skip_videos=False) if skip_videos else []
            if fallback_raw:
                return AdbSourceResult(
                    status="no_readable_image_posts", query=cleaned_query, source_url=launch_uri,
                    battery=battery.to_dict(), ui_text=feed_snapshot.text,
                    error="no_readable_image_posts",
                    details={"skipped_video_count": len(fallback_raw)},
                ).to_dict()
            return AdbSourceResult(
                status="no_feed_cards", query=cleaned_query, source_url=launch_uri,
                battery=battery.to_dict(), ui_text=feed_snapshot.text,
                error="no_visible_readable_feed_card",
                details=(
                    {"feed_recovery": "detail_back"}
                    if recovered_from_detail else {}
                ),
            ).to_dict()

        card, detail_snapshot, skipped, opening_error = await open_readable_post(
            self, serial, feed_snapshot, set(exclude_ids or set()),
            retry_recommend=not cleaned_query, allow_videos=allow_videos,
            exclude_content_keys=exclude_content_keys)
        if opening_error:
            return AdbSourceResult(status=opening_error, error=opening_error,
                query=cleaned_query, source_url=launch_uri, battery=battery.to_dict(),
                details=skipped).to_dict()
        guard = self._guard_snapshot(detail_snapshot)
        if guard:
            await self._return_to_feed(serial, detail_snapshot, force=True)
            return AdbSourceResult(
                status=guard, query=cleaned_query, source_url=launch_uri,
                title=card.text[:200], battery=battery.to_dict(),
                ui_text=detail_snapshot.text, error=guard, details=skipped,
            ).to_dict()

        if allow_videos and video_detail(detail_snapshot):
            from xhs_video.reader import read_video_post

            video_res = await read_video_post(
                self, serial, detail_snapshot, card=card, cfg=video_cfg
            )
            if video_res.get("status") in {
                "consent_required", "verification_required", "risk_detected",
                "popup_detected", "login_required",
            }:
                await self._return_to_feed(serial, detail_snapshot, force=True)
                feed_return = "guard_back"
            else:
                feed_return = await self._return_to_feed(serial, detail_snapshot, force=True)
            video_res.setdefault("query", cleaned_query)
            if not video_res.get("source_url"):
                video_res["source_url"] = launch_uri or f"{XHS_DEEP_LINK_SCHEME}://homefeed"
            video_res.setdefault("battery", battery.to_dict())
            video_res["source_id"] = card.fingerprint
            video_res["details"] = {
                **skipped,
                "selected_bounds": card.bounds,
                "selected_card_text": card.text[:500],
                "screen_size": [detail_snapshot.width, detail_snapshot.height],
                "feed_return": feed_return,
            }
            return video_res

        note = readable_note(detail_snapshot)
        if not note:
            return AdbSourceResult(
                status='post_open_unconfirmed', query=cleaned_query,
                battery=battery.to_dict(), error='post_detail_not_verified',
                details={**skipped, 'failure_stage': 'post_verification',
                         'ui_available': detail_snapshot.available,
                         'ui_changed_after_tap': detail_snapshot.raw_xml != feed_snapshot.raw_xml,
                         'visible_card_count': len(visible_cards(detail_snapshot)),
                         'detail_structure_observed': _looks_like_detail(detail_snapshot)},
            ).to_dict()

        from .xhs_gallery import collect, position
        gallery_initial = position(detail_snapshot.root)
        frames: list[dict[str, Any]] = []
        gallery_stop = ''
        seen_screens: set[str] = set()

        def gallery_matches(current: UiSnapshot) -> bool:
            """Reject overlays and visible evidence for a different note."""
            from .xhs_profile_navigation import normalized

            nonlocal gallery_stop
            guard = self._guard_snapshot(current)
            if guard:
                gallery_stop = guard
                return False
            observed = readable_note(current)
            if observed is not None:
                if (any(observed.get(key) != note.get(key) for key in ('note_title', 'note_body'))
                        or normalized(observed.get('note_author', '')) != normalized(note.get('note_author', ''))):
                    gallery_stop = 'gallery_note_changed'
                    return False
                return True
            # Tall images can hide the title/body.  The already-confirmed post
            # still has to retain the native header author and consecutive
            # page/total evidence before we take another screenshot.
            author = normalized(note['note_author'])
            if not author:
                gallery_stop = 'gallery_post_unconfirmed'
                return False
            w = max(1080, current.width)
            h = max(2290, current.height)
            names = [
                node.get('text', '')
                for node in current.root.iter('node')
                if node.get('resource-id') == 'com.xingin.xhs:id/nickNameTV'
                and normalized(node.get('text', '')) == author
                and (bounds := _parse_bounds(node.get('bounds', '')))
                and bounds[2] > bounds[0]
                and bounds[3] > bounds[1]
            ]
            if not names:
                names = [
                    node.get('text', '')
                    for node in current.root.iter('node')
                    if normalized(node.get('text', '')) == author
                    and (bounds := _parse_bounds(node.get('bounds', '')))
                    and h * 0.03 <= bounds[1] < h * 0.14
                    and w * 0.14 <= bounds[0] < w * 0.70
                ]
            if len(names) != 1:
                gallery_stop = 'gallery_post_unconfirmed'
                return False
            return True

        async def capture_gallery(current: UiSnapshot, label: str):
            nonlocal gallery_stop
            if not gallery_matches(current):
                return False
            from behavior_scheduler.execution_context import emit_tool_progress
            preview_pos = position(current.root)
            if preview_pos:
                await emit_tool_progress(f'正在截取小红书图文第 {preview_pos[0]}/{preview_pos[1]} 张…')
            image = await self._screenshot(serial)
            if image is None:
                gallery_stop = 'gallery_screenshot_failed'
                return False
            raw = _decode_base64_bytes(image)
            digest = hashlib.sha256(raw).hexdigest() if raw else ''
            content_digest = _screen_dedupe_digest(raw)
            if not raw or content_digest in seen_screens:
                gallery_stop = 'gallery_duplicate_or_empty_screen'
                return False
            current_position = position(current.root)
            if not current_position:
                gallery_stop = 'gallery_position_unavailable'
                return False
            seen_screens.add(content_digest)
            frames.append({'label': label, 'page': current_position[0], 'total': current_position[1],
                           'screenshot_base64': image, 'screenshot_sha256': digest,
                           'screenshot_bytes': len(raw), 'ui_text': current.text[:20000]})
            return True

        async def refresh_gallery():
            return await self._dump_ui(serial)

        async def advance_gallery():
            swipe_args = _scaled_swipe(detail_snapshot.width, detail_snapshot.height, 900, 900, 180, 900, 280)
            result = await self._run_device(serial, *swipe_args)
            if result is None or result.returncode:
                raise ValueError('gallery_swipe_failed')
            await self._sleeper(self.post_wait_seconds)

        async def retreat_gallery():
            swipe_args = _scaled_swipe(detail_snapshot.width, detail_snapshot.height, 180, 900, 900, 900, 280)
            result = await self._run_device(serial, *swipe_args)
            if result is None or result.returncode:
                raise ValueError('gallery_rewind_failed')
            await self._sleeper(self.post_wait_seconds)

        from xhs_interactions.post_navigation import capture_locator
        gallery_complete = False
        initial_detail = detail_snapshot
        on_verified_detail = True
        comment_locator = None
        if gallery_initial and (note['note_title'] or note['note_body'].strip()):
            from behavior_scheduler.execution_context import emit_tool_progress
            await emit_tool_progress('正在核对原帖作者主页信息…')
            comment_locator = await capture_locator(self, serial, detail_snapshot)
        if gallery_initial:
            try:
                detail_snapshot, gallery_complete = await collect(
                    detail_snapshot, get_position=lambda current: position(current.root) if current.available and gallery_matches(current) else None,
                    capture=capture_gallery, advance=advance_gallery, refresh=refresh_gallery,
                    retreat=retreat_gallery, require_first=True, limit=gallery_initial[1])
            except ValueError as exc:
                gallery_stop = str(exc)
            if not frames:
                current = position(detail_snapshot.root) if not gallery_stop and gallery_matches(detail_snapshot) else None
                if (not current or current[1] != gallery_initial[1] or
                        not await capture_gallery(detail_snapshot, f'image_{current[0]}_of_{current[1]}')):
                    return {'status': 'gallery_capture_failed', 'error': gallery_stop or 'first_page_unconfirmed'}
            if gallery_stop or not gallery_matches(detail_snapshot):
                # Keep only previously captured evidence. The current screen
                # may be a different app; do not scroll, tap the author or Back.
                on_verified_detail = False
                detail_snapshot = initial_detail
        # A no-gallery post still retains the established single-screen
        # material.  For a gallery, page one is the compatibility screenshot.
        screenshot = frames[0]['screenshot_base64'] if frames else await self._screenshot(serial)
        if screenshot is None:
            await self._return_to_feed(serial, detail_snapshot, force=True)
            return AdbSourceResult(
                status="screenshot_failed", query=cleaned_query, source_url=launch_uri,
                source_id=card.fingerprint, title=card.text[:200], battery=battery.to_dict(),
                ui_text=detail_snapshot.text, error="screenshot_failed",
            ).to_dict()
        swipe_count = 0

        # A single bounded read-more gesture is allowed only when the detail
        # hierarchy is sparse.  We do not swipe indefinitely or retry a failed
        # gesture.  Every swipe is a fixed, non-semantic ADB input action.
        if on_verified_detail and self.max_swipes and len(detail_snapshot.text) < self.min_detail_text:
            read_swipe = _scaled_swipe(detail_snapshot.width, detail_snapshot.height, 540, 1900, 540, 700, 280)
            swipe = await self._run_device(serial, *read_swipe)
            if swipe is not None and swipe.returncode == 0:
                swipe_count = 1
                await self._sleeper(self.post_wait_seconds)
                after_swipe = await self._dump_ui(serial)
                guard = self._guard_snapshot(after_swipe)
                if guard:
                    await self._return_to_feed(serial, after_swipe, force=True)
                    return AdbSourceResult(
                        status=guard, query=cleaned_query, source_url=launch_uri,
                        source_id=card.fingerprint, title=card.text[:200],
                        battery=battery.to_dict(), ui_text=after_swipe.text,
                        swipe_count=swipe_count, error=guard,
                    ).to_dict()
                detail_snapshot = after_swipe
                # Do not replace a proven gallery page with a text-reading
                # screen.  That scroll is intentionally separate from media.
                if not frames:
                    refreshed = await self._screenshot(serial)
                    if refreshed is not None:
                        screenshot = refreshed

        screenshot_bytes = _decode_base64_bytes(screenshot)
        screenshot_sha = hashlib.sha256(screenshot_bytes).hexdigest() if screenshot_bytes else ""
        # The card title is evidence from the feed hierarchy; prefer a detail
        # line when present but never derive a title from model output.
        note = readable_note(detail_snapshot) or note
        title = note['note_title'] or '未显示独立标题的图文'
        source_id = card.fingerprint
        if comment_locator is None and on_verified_detail and (note['note_title'] or note['note_body'].strip()):
            from behavior_scheduler.execution_context import emit_tool_progress
            await emit_tool_progress('正在核对原帖作者主页信息…')
            comment_locator = await capture_locator(self, serial, detail_snapshot)
        # Leave the dedicated phone on the list/search page so the next
        # independent node can choose another visible card. This is one fixed
        # navigation action, never a semantic or social interaction.
        feed_return = await self._return_to_feed(serial, detail_snapshot, force=True) if on_verified_detail else 'navigation_stopped'
        result = AdbSourceResult(
            status="success",
            source_id=source_id,
            source_url=launch_uri or f"{XHS_DEEP_LINK_SCHEME}://homefeed",
            query=cleaned_query,
            title=title[:200],
            ui_text=detail_snapshot.text[:6000],
            screenshot_base64=screenshot,
            screenshot_sha256=screenshot_sha,
            screenshot_bytes=len(screenshot_bytes),
            swipe_count=swipe_count,
            battery=battery.to_dict(),
            details={
                **skipped,
                "selected_bounds": card.bounds,
                "selected_card_text": card.text[:500],
                "screen_size": [detail_snapshot.width, detail_snapshot.height],
                "feed_return": feed_return,
            },
        ).to_dict(include_screenshot=True)
        result.update(note_author=note['note_author'], article_text=note['note_body'],
                      post_verified=True)
        if frames:
            result['frames'] = frames
        declared_total = gallery_initial[1] if gallery_initial else 0
        result['gallery_capture'] = {
            'status': ('complete' if gallery_complete else (gallery_stop or ('not_gallery' if not declared_total else 'partial'))),
            'declared_total': declared_total,
            'captured_pages': [frame['page'] for frame in frames],
            'page_limit': declared_total,
            'capture_complete': gallery_complete,
        }
        result['coverage'] = {'text': 'partial',
            'images': 'all_captured' if gallery_complete else ('visible_screen' if not declared_total else 'partial_or_unknown'),
            'video': 'not_played'}
        if comment_locator:
            result['comment_locator'] = comment_locator
        return result

    async def _invoke(
        self, argv: Sequence[str], *, timeout_seconds: float | None = None
    ) -> AdbCommandResult | None:
        if not self._allowed_argv(argv):
            # The model never supplies argv, but keeping the guard here makes
            # the module boundary explicit even if a future caller reuses a
            # private helper incorrectly.
            logger.warning("blocked non-whitelisted ADB operation")
            return None
        cmd_timeout = max(
            1.0,
            float(timeout_seconds if timeout_seconds is not None else self.command_timeout_seconds),
        )
        try:
            if self._runner is _default_runner:
                pending = asyncio.create_task(asyncio.to_thread(self._runner, argv, cmd_timeout))
                try:
                    result = await asyncio.shield(pending)
                except asyncio.CancelledError:
                    # Hold the device lease until the in-flight fixed command exits.
                    await asyncio.shield(pending)
                    raise
            else:
                result = self._runner(argv, cmd_timeout)
        except TypeError:
            # Tiny test doubles often accept only argv.  This compatibility
            # branch does not alter the production fixed-argv boundary.
            try:
                result = self._runner(argv)  # type: ignore[misc]
            except Exception as exc:
                logger.debug("ADB command unavailable: %s", type(exc).__name__)
                return None
        except (FileNotFoundError, OSError, subprocess.TimeoutExpired) as exc:
            logger.debug("ADB command unavailable: %s", type(exc).__name__)
            return None
        except Exception as exc:
            logger.debug("ADB command failed: %s", type(exc).__name__)
            return None
        try:
            if inspect.isawaitable(result):
                result = await result
            if isinstance(result, AdbCommandResult):
                return result
            return AdbCommandResult(
                returncode=int(getattr(result, "returncode", 0) or 0),
                stdout=getattr(result, "stdout", "") or "",
                stderr=getattr(result, "stderr", "") or "",
            )
        except Exception as exc:
            logger.debug("ADB result invalid: %s", type(exc).__name__)
            return None

    async def _run_device(
        self, serial: str, *args: str, timeout_seconds: float | None = None
    ) -> AdbCommandResult | None:
        # All callers pass literals from the allow-list.  No public method
        # accepts a shell string or arbitrary command supplied by the model.
        result = await self._invoke(("adb", "-s", serial, *args), timeout_seconds=timeout_seconds)
        if args[:3] == ('shell', 'am', 'start') and result and result.returncode == 0:
            from xhs_actions.visit import opened
            opened(self, serial)
        return result

    async def record_video_with_scrcpy(
        self,
        serial: str,
        duration_seconds: int,
        local_path: str,
        *,
        include_audio: bool = True,
    ) -> tuple[bool, str]:
        """Record bounded screen video + internal device audio via scrcpy into a local MP4."""
        if self._runner is not _default_runner:
            return False, "scrcpy_skipped_in_mock_runner"
        if not serial or any(ch.isspace() for ch in str(serial)):
            return False, "invalid_serial"
        if not isinstance(local_path, str) or not local_path.lower().endswith(".mp4") or ".." in local_path:
            return False, "invalid_local_video_path"
        from xhs_video.config import find_scrcpy

        scrcpy_exe = find_scrcpy()
        if not scrcpy_exe:
            return False, "scrcpy_not_installed"

        dur = max(5, min(300, int(duration_seconds)))
        target = Path(local_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        adb_bin = shutil.which("adb")

        async def _run_scrcpy(with_audio: bool) -> tuple[int, str]:
            cmd = [
                scrcpy_exe,
                "-s",
                str(serial),
                "--no-playback",
                "--no-window",
                "--no-control",
                "--max-size=960",
                "--video-bit-rate=2M",
                "--max-fps=15",
                f"--time-limit={dur}",
                "--record-format=mp4",
                f"--record={target}",
            ]
            if with_audio:
                cmd.extend(["--audio-source=output", "--audio-codec=aac"])
            else:
                cmd.append("--no-audio")

            def _exec() -> tuple[int, str]:
                env = os.environ.copy()
                if adb_bin:
                    env["ADB"] = adb_bin
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                try:
                    out, err = proc.communicate(timeout=float(dur) + 25.0)
                    return int(proc.returncode or 0), ((err or "") + "\n" + (out or "")).strip()
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.communicate(timeout=5.0)
                    except Exception:
                        proc.kill()
                        proc.communicate()
                    return -1, "scrcpy_timeout"

            return await asyncio.to_thread(_exec)

        rc, _log_text = await _run_scrcpy(include_audio)
        if (rc != 0 or not target.is_file() or target.stat().st_size == 0) and include_audio:
            if target.is_file():
                try:
                    target.unlink()
                except OSError:
                    pass
            rc, _log_text = await _run_scrcpy(False)
        if rc == 0 and target.is_file() and target.stat().st_size > 0:
            return True, ""
        if target.is_file():
            try:
                target.unlink()
            except OSError:
                pass
        return False, (f"scrcpy_failed:rc={rc}" if rc != 0 else "scrcpy_empty_file")

    async def record_video_clip(self, serial: str, duration_seconds: int, local_path: str) -> tuple[bool, str]:
        """Record a bounded screen clip on the dedicated phone, pull it locally, and clean device temp."""
        if self._screenrecord_unavailable:
            return False, "screenrecord_unavailable"
        dur = max(5, min(180, int(duration_seconds)))
        if not isinstance(local_path, str) or not local_path.lower().endswith(".mp4") or ".." in local_path:
            return False, "invalid_local_video_path"
        try:
            rec = await self._run_device(
                serial,
                "shell",
                "screenrecord",
                "--bit-rate",
                "3000000",
                "--time-limit",
                str(dur),
                REMOTE_VIDEO_CAPTURE_PATH,
                timeout_seconds=float(dur) + 25.0,
            )
            if rec is None or rec.returncode != 0:
                err_txt = _text(rec.stderr if rec else "") + _text(rec.stdout if rec else "")
                if (rec is not None and rec.returncode == 127) or "not found" in err_txt or "inaccessible" in err_txt:
                    self._screenrecord_unavailable = True
                    return False, "screenrecord_unavailable"
                return False, "screenrecord_failed"
            pulled = await self._run_device(
                serial,
                "pull",
                REMOTE_VIDEO_CAPTURE_PATH,
                local_path,
                timeout_seconds=30.0,
            )
            if pulled is None or pulled.returncode != 0:
                return False, "screenrecord_pull_failed"
            return True, ""
        finally:
            await self._run_device(
                serial, "shell", "rm", "-f", REMOTE_VIDEO_CAPTURE_PATH, timeout_seconds=10.0
            )

    async def capture_video_screenshots(
        self,
        serial: str,
        *,
        target_frames: int,
        duration_seconds: int | None,
        max_duration_seconds: int,
    ) -> list[tuple[float, bytes]]:
        """Timed screencap burst fallback when screenrecord is absent on OEM Android."""
        window = (
            min(max_duration_seconds, max(6, duration_seconds))
            if isinstance(duration_seconds, int) and duration_seconds > 0
            else min(max_duration_seconds, 18)
        )
        count = max(3, min(14, int(target_frames)))
        step = window / float(count)
        t0 = time.monotonic()
        snaps: list[tuple[float, bytes]] = []
        for idx in range(count):
            elapsed = time.monotonic() - t0
            if idx > 0:
                if elapsed >= window + 2.0:
                    break
                wait = max(0.0, idx * step - elapsed)
                if wait > 0:
                    await self._sleeper(wait)
            b64 = await self._screenshot(serial)
            raw = _decode_base64_bytes(b64) if b64 else b""
            if raw:
                ts = max(round(time.monotonic() - t0, 2), round(idx * step * 0.01, 2))
                snaps.append((ts, raw))
        return snaps

    @classmethod
    def _allowed_argv(cls, argv: Sequence[str]) -> bool:
        """Validate the complete ADB argv before it reaches subprocess."""

        parts = tuple(str(item) for item in argv)
        if parts == ("adb", "devices"):
            return True
        if len(parts) < 4 or parts[0:2] != ("adb", "-s") or not parts[2]:
            return False
        return cls._allowed_device_args(parts[3:])

    @staticmethod
    def _allowed_device_args(args: Sequence[str]) -> bool:
        """Fixed command allow-list; no shell, package-private data, or root."""

        parts = tuple(str(item) for item in args)
        if parts in {
            ("get-state",),
            ("shell", "dumpsys", "battery"),
            ("shell", "dumpsys", "window", "policy"),
            ("shell", "uiautomator", "dump", REMOTE_UI_DUMP_PATH),
            ("shell", "uiautomator", "dump", "--compressed", REMOTE_UI_DUMP_PATH),
            ("shell", "cat", REMOTE_UI_DUMP_PATH),
            ("shell", "rm", "-f", REMOTE_VIDEO_CAPTURE_PATH),
            ("exec-out", "screencap", "-p"),
            ("shell", "input", "keyevent", "KEYCODE_WAKEUP"),
            ("shell", "input", "keyevent", "KEYCODE_BACK"),
            ("shell", "input", "swipe", "540", "1900", "540", "700", "280"),
            ("shell", "input", "swipe", "900", "900", "180", "900", "280"),
            ("shell", "input", "swipe", "180", "900", "900", "900", "280"),
            ("shell", "input", "swipe", "540", "1800", "540", "1200", "700"),
        }:
            return True
        if (
            parts[:2] == ("shell", "screenrecord")
            and parts[-1] == REMOTE_VIDEO_CAPTURE_PATH
            and parts in {
                ("shell", "screenrecord", "--time-limit", parts[-2], REMOTE_VIDEO_CAPTURE_PATH),
                ("shell", "screenrecord", "--bit-rate", "3000000", "--time-limit", parts[-2], REMOTE_VIDEO_CAPTURE_PATH),
            }
        ):
            try:
                limit = int(parts[-2])
            except (TypeError, ValueError):
                return False
            return 5 <= limit <= 180
        if len(parts) == 3 and parts[:2] == ("pull", REMOTE_VIDEO_CAPTURE_PATH):
            dst = parts[2]
            return bool(
                dst
                and dst.lower().endswith(".mp4")
                and ".." not in dst
                and not any(ch in dst for ch in ("\x00", "\n", "\r"))
            )
        if len(parts) in (7, 8) and parts[:3] == ("shell", "input", "swipe"):
            try:
                x1, y1, x2, y2 = (int(v) for v in parts[3:7])
                duration = int(parts[7]) if len(parts) == 8 else 300
            except (TypeError, ValueError):
                return False
            return (
                0 <= x1 <= 2160 and 0 <= x2 <= 2160
                and 0 <= y1 <= 4320 and 0 <= y2 <= 4320
                and (abs(x1 - x2) <= 40 or abs(y1 - y2) <= 40)
                and 50 <= duration <= 2000
            )
        if len(parts) == 5 and parts[:3] == ("shell", "input", "tap"):
            try:
                x, y = int(parts[3]), int(parts[4])
            except (TypeError, ValueError):
                return False
            return 0 <= x <= 2160 and 0 <= y <= 4320
        if len(parts) >= 10 and parts[:4] == ("shell", "am", "start", "-W"):
            # Only the two app routes built in fetch_one are valid.  URI
            # characters are already percent-encoded by the adapter.
            main = parts[4:] == (
                "-a", "android.intent.action.MAIN",
                "-c", "android.intent.category.LAUNCHER",
                "-n", f"{XIAOHONGSHU_PACKAGE}/{XIAOHONGSHU_LAUNCH_ACTIVITY}",
            )
            if main:
                return True
            if len(parts[4:]) != 6:
                return False
            return parts[4] == "-a" and parts[5] == "android.intent.action.VIEW" \
                and parts[6] == "-d" \
                and parts[7].startswith(f"{XHS_DEEP_LINK_SCHEME}://search/result?keyword=") \
                and parts[8] == "-p" and parts[9] == XIAOHONGSHU_PACKAGE
        return False

    async def _select_device(self) -> tuple[str | None, str]:
        result = await self._invoke(("adb", "devices"))
        if result is None:
            return None, "adb_unavailable"
        if result.returncode != 0:
            return None, "adb_unavailable"
        entries: list[tuple[str, str]] = []
        for line in _text(result.stdout).splitlines():
            line = line.strip()
            if not line or line.lower().startswith("list of devices"):
                continue
            parts = re.split(r"\s+", line)
            if len(parts) < 2:
                continue
            serial, state = parts[0].strip(), parts[1].strip().lower()
            if serial:
                entries.append((serial, state))

        if self._configured_serial:
            for serial, state in entries:
                if serial == self._configured_serial:
                    if state == "device":
                        return serial, "ok"
                    if state == "unauthorized":
                        return None, "adb_unauthorized"
                    return None, "device_disconnected"
            # A configured route that is not enumerated is intentionally not
            # replaced by another phone.
            return None, "device_disconnected"

        from android_device_gateway.discovery import dedupe_ready_serials, device_rows, reconnect_wireless, remember_wireless_endpoint
        ready = dedupe_ready_serials(entries)
        if len(ready) == 1:
            remember_wireless_endpoint(ready[0])
            return ready[0], "ok"
        if len(ready) > 1:
            return None, "ambiguous_devices"
        if any(state == "unauthorized" for _, state in entries):
            return None, "adb_unauthorized"
        if self._runner is _default_runner:
            if await reconnect_wireless():
                result = await self._invoke(("adb", "devices"))
                rows = device_rows(_text(result.stdout if result else ''))
                ready = dedupe_ready_serials(rows)
                if len(ready) == 1:
                    remember_wireless_endpoint(ready[0])
                    return ready[0], 'ok'
        return None, "device_disconnected"

    async def _device_state(self, serial: str) -> str:
        result = await self._run_device(serial, "get-state")
        if result is None or result.returncode != 0:
            return ""
        state = _text(result.stdout).strip().splitlines()
        return state[0].strip().lower() if state else ""

    async def _read_battery(self, serial: str) -> BatterySnapshot | None:
        result = await self._run_device(serial, "shell", "dumpsys", "battery")
        if result is None or result.returncode != 0:
            return None
        return parse_battery_dump(_text(result.stdout))

    async def _wake_and_unlock(self, serial: str) -> str:
        # KEYCODE_WAKEUP is deliberately sent for every node.  It is the only
        # wake action and does not configure a wake lock/stay-awake policy.
        wake = await self._run_device(
            serial, "shell", "input", "keyevent", "KEYCODE_WAKEUP"
        )
        if wake is None or wake.returncode != 0:
            return "wake_failed"
        policy = await self._run_device(serial, "shell", "dumpsys", "window", "policy")
        policy_text = _text(policy.stdout) if policy is not None else ""
        if _keyguard_showing(policy_text):
            # The dedicated phone has no PIN/password.  Use one fixed bounded
            # swipe only when Android reports a lock screen; never guess a PIN.
            unlock = await self._run_device(
                serial, "shell", "input", "swipe", "540", "1900", "540", "700", "280"
            )
            if unlock is None or unlock.returncode != 0:
                return "unlock_failed"
            await self._sleeper(self.post_wait_seconds)
            verified = await self._run_device(
                serial, "shell", "dumpsys", "window", "policy"
            )
            verified_text = _text(verified.stdout) if verified is not None else ""
            if not verified_text or _keyguard_showing(verified_text):
                return "unlock_failed"
        return "ok"

    @staticmethod
    def _ui_dump_failed(result: AdbCommandResult | None) -> bool:
        """Return True when uiautomator dump failed even if exit code stayed 0."""
        return is_ui_dump_failed(result)

    async def _dump_ui(self, serial: str) -> UiSnapshot:
        dumped = await self._run_device(serial, "shell", "uiautomator", "dump", REMOTE_UI_DUMP_PATH)
        if self._ui_dump_failed(dumped):
            # Animated feeds/videos can fail idle detection with rc=0 while leaving stale XML on disk;
            # retry with --compressed before refusing to read stale hierarchy.
            dumped = await self._run_device(
                serial, "shell", "uiautomator", "dump", "--compressed", REMOTE_UI_DUMP_PATH
            )
        if self._ui_dump_failed(dumped):
            return UiSnapshot(root=None, text="")
        content = await self._run_device(serial, "shell", "cat", REMOTE_UI_DUMP_PATH)
        if content is None or content.returncode != 0:
            return UiSnapshot(root=None, text="")
        return parse_ui_dump(_text(content.stdout))

    async def _screenshot(self, serial: str) -> str | None:
        result = await self._run_device(serial, "exec-out", "screencap", "-p")
        if result is None or result.returncode != 0:
            return None
        raw = result.stdout if isinstance(result.stdout, bytes) else _text(result.stdout).encode()
        if not raw:
            return None
        return base64.b64encode(raw).decode("ascii")

    async def _vision_recover_read_navigation(self, serial: str, snapshot: UiSnapshot) -> UiSnapshot | None:
        """One optional recovery tap among observed read-navigation controls.

        This is intentionally unavailable on verification, editor, consent and
        non-XHS screens.  ``navigation_vision`` cannot generate an action or
        coordinates: it selects one UIAutomator candidate and this method
        immediately re-reads the resulting native hierarchy.
        """
        if self._guard_snapshot(snapshot) or not snapshot.available:
            return None
        from xhs_actions.navigation_vision import candidates, is_blocked, select_read_navigation
        allowed = ('首页', '发现', '推荐', '搜索', '用户', '返回', '关闭', '取消', '以后再说', '知道了', '我知道了')
        rows = []
        for node in snapshot.root.iter('node'):
            bounds = _parse_bounds(node.get('bounds', ''))
            if bounds:
                rows.append({**node.attrib, 'box': bounds})
        image = await self._screenshot(serial)
        if not image:
            return None
        try:
            pixels = base64.b64decode(image, validate=True)
        except (ValueError, TypeError):
            return None
        candidate = await select_read_navigation(rows, pixels, allowed=allowed)
        if candidate is None:
            return None
        current = await self._dump_ui(serial)
        if self._guard_snapshot(current) or not current.available:
            return None
        current_rows = []
        for node in current.root.iter('node'):
            bounds = _parse_bounds(node.get('bounds', ''))
            if bounds:
                current_rows.append({**node.attrib, 'box': bounds})
        if is_blocked(current_rows):
            return None
        target_sig = (candidate['label'], candidate['bounds'], candidate['resource_id'])
        if not any(
            (item['label'], item['bounds'], item['resource_id']) == target_sig
            for item in candidates(current_rows, allowed=allowed)
        ):
            return None
        left, top, right, bottom = candidate['bounds']
        result = await self._run_device(
            serial, 'shell', 'input', 'tap', str((left + right) // 2), str((top + bottom) // 2),
        )
        if result is None or result.returncode != 0:
            return None
        await self._sleeper(self.post_wait_seconds)
        refreshed = await self._dump_ui(serial)
        return None if self._guard_snapshot(refreshed) else refreshed

    async def _return_to_feed(
        self, serial: str, snapshot: UiSnapshot, *, force: bool = False
    ) -> str:
        """Return from a detail view with one fixed, bounded Back action."""

        if not force and not _looks_like_detail(snapshot):
            return "not_detail"
        result = await self._run_device(
            serial, "shell", "input", "keyevent", "KEYCODE_BACK"
        )
        if result is None or result.returncode != 0:
            return "back_failed"
        await self._sleeper(self.post_wait_seconds)
        return "detail_back"

    @staticmethod
    def _pick_title(text: str, *, fallback: str) -> str:
        lines = [line.strip() for line in re.split(r"[\r\n]+", text or "") if line.strip()]
        ignored = {"首页", "发现", "关注", "消息", "我", "返回", "评论"}
        for line in lines:
            line = _normalize_ui_text(line)
            if line and line not in ignored and len(line) >= 2:
                return line
        return _normalize_ui_text(fallback)[:200]

    @staticmethod
    def _guard_snapshot(snapshot: UiSnapshot) -> str:
        if not snapshot.available:
            return "ui_dump_failed"
        text = snapshot.text
        lowered = text.lower()
        if any(marker in text for marker in ("个人信息保护", "隐私政策", "用户协议")):
            return "consent_required"
        if any(marker in text for marker in ("验证码", "安全验证", "人机验证", "账号异常", "风控")):
            return "verification_required" if "验证码" in text or "验证" in text else "risk_detected"
        non_xhs = {pkg for pkg in snapshot.packages if pkg and pkg != XIAOHONGSHU_PACKAGE}
        if non_xhs:
            return "popup_detected"
        if any(marker in lowered for marker in ("network error", "网络异常", "加载失败")):
            return "popup_detected"
        # ``登录`` is also a persistent corner action on anonymous feed/detail
        # pages.  It must not hide otherwise valid public evidence.  Only a
        # full login/empty screen is gated; visible cards or substantive detail
        # text are sufficient for anonymous read-only browsing.
        if "登录" in text or "登陆" in text:
            if visible_cards(snapshot) or _has_detail_evidence(text):
                return ""
            return "login_required"
        return ""


def _verified_note(snapshot: UiSnapshot):
    """Require the same native title/body/author evidence as the reply path."""
    if not snapshot.available:
        return None
    from xhs_interactions.native import as_row
    from xhs_interactions.post_navigation import note_material
    return note_material(
        snapshot.root, [as_row(n) for n in snapshot.root.iter('node')],
        allow_titleless=False, allow_video=False,
    )


def _has_detail_evidence(text: str) -> bool:
    """Recognize bounded post text while excluding a login-only prompt."""

    compact = _normalize_ui_text(text)
    for marker in ("登录", "登陆", "注册", "手机号登录", "验证码登录"):
        compact = compact.replace(marker, " ")
    compact = _normalize_ui_text(compact)
    if not compact:
        return False
    # Login screens often contain only short labels.  A longer readable body
    # is evidence of a detail page, but remains a heuristic—not an assertion
    # that the complete post/media was read.
    return len(compact) >= max(40, DEFAULT_MIN_DETAIL_TEXT)


def _looks_like_detail(snapshot: UiSnapshot) -> bool:
    """Recognize a readable post detail without treating it as a feed card."""

    if not snapshot.available or visible_cards(snapshot):
        return False
    if _has_detail_evidence(snapshot.text):
        return True
    # Small but readable detail fixtures/OEM hierarchies often expose a
    # ScrollView/WebView with less than the normal evidence threshold.  The
    # structural marker is enough to justify one Back recovery; it is not used
    # to claim that the post itself contains sufficient evidence.
    compact = _normalize_ui_text(snapshot.text)
    if len(compact) < 24:
        return False
    return any(
        any(marker in str(element.attrib.get("class", "")).lower()
            for marker in ("scrollview", "webview"))
        for element in snapshot.root.iter()
    )


def _keyguard_showing(policy_text: str) -> bool:
    """Recognize common Android/OEM keyguard status spellings."""

    for pattern in (
        r"mshowinglockscreen\s*=\s*true",
        r"mkeyguardshowing\s*=\s*true",
        r"iskeyguardshowing\s*=\s*true",
        r"keyguardshowing\s*=\s*true",
        # Several OEM builds expose the state under
        # ``KeyguardServiceDelegate showing=true`` instead of one of the
        # m*/is* spellings above.  Keep this exact field match narrow enough
        # that ``showingAndNotOccluded`` does not count by accident.
        r"\bshowing\s*=\s*true",
        r"mdreaminglockscreen\s*=\s*true",
    ):
        if re.search(pattern, policy_text, flags=re.IGNORECASE):
            return True
    return False


def _is_usb_connection_panel(snapshot: UiSnapshot) -> bool:
    """Match only the dedicated phone's observed Android USB-mode sheet."""

    if snapshot.packages != frozenset({"com.android.systemui"}):
        return False
    text = _normalize_ui_text(snapshot.text)
    return "USB 用于" in text and any(
        marker in text for marker in ("仅充电", "传输文件", "传输照片", "USB 网络共享")
    )


def _decode_base64_bytes(value: str) -> bytes:
    try:
        return base64.b64decode(value, validate=False) if value else b""
    except (ValueError, TypeError):
        return b""


__all__ = [
    "AdbCommandResult",
    "AdbSourceResult",
    "AdbXiaohongshuSource",
    "BatterySnapshot",
    "REMOTE_UI_DUMP_PATH",
    "XIAOHONGSHU_PACKAGE",
    "XIAOHONGSHU_LAUNCH_ACTIVITY",
    "parse_battery_dump",
    "parse_ui_dump",
    "visible_cards",
]
