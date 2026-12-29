"""
歌曲信息丰富器 — NetEaseProvider 搜索/音频 + 歌词 + Memory V2 记忆检索
"""

import asyncio
import json as _json
import os
import re
import sys
import time
import logging
from pathlib import Path
from typing import Optional, List

import httpx

from .models import SongIdentity, SongMetadata

logger = logging.getLogger(__name__)

NETEASE_LYRIC_URL = "http://music.163.com/api/song/lyric"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
LYRICS_SNIPPET_MAX = 0     # 0=不截断，全量歌词
MEMORY_TOP_K = 3            # 记忆检索条数
MEMORY_CAP = 200            # 每条记忆截断字符数
MELODY_TIMEOUT = 300        # 旋律分析超时（秒）
PREVIEW_SUMMARY_PREFIX = "【仅官方试听片段"
PREVIEW_UPGRADE_COOLDOWN_SECONDS = 6 * 3600


def is_preview_melody(record: Optional[dict] = None, melody_summary: str = "") -> bool:
    """Return True when a melody record or summary represents an official preview clip.

    A preview summary prefix always wins over a stale ``is_preview=False`` flag so
    mixed legacy/upgraded records cannot silently skip full-song re-analysis.
    """
    if isinstance(record, dict):
        if record.get("is_preview") is True or record.get("melody_is_preview"):
            return True
        for key in ("melody_summary", "structure_summary"):
            if str(record.get(key) or "").strip().startswith(PREVIEW_SUMMARY_PREFIX):
                return True
    return str(melody_summary or "").strip().startswith(PREVIEW_SUMMARY_PREFIX)


def _is_unverified_outer_clip(
    data: dict,
    expected_duration_sec: Optional[float] = None,
) -> bool:
    """Return True when an outer URL track lacks full-song proof."""
    try:
        audio_dur = float(data.get("duration") or 0.0)
    except (TypeError, ValueError):
        return True
    if audio_dur <= 0:
        return True
    if expected_duration_sec is not None and expected_duration_sec > 0:
        return audio_dur < expected_duration_sec * 0.75
    return audio_dur < 60.0


def preview_upgrade_due(
    checked_at,
    *,
    now: Optional[float] = None,
    cooldown_seconds: float = PREVIEW_UPGRADE_COOLDOWN_SECONDS,
    auth_updated_at: float = 0.0,
) -> bool:
    """Return True when a cached preview analysis is eligible for a full-song retry."""
    if checked_at is None or checked_at == "":
        return True
    try:
        last = float(checked_at)
    except (TypeError, ValueError):
        return True
    if float(auth_updated_at or 0.0) > last:
        return True
    current = time.time() if now is None else float(now)
    return (current - last) >= max(0.0, float(cooldown_seconds))


async def enrich_song(identity: SongIdentity) -> SongMetadata:
    """
    丰富歌曲信息：
    1. 网易云搜索 → 获取 song_id + 歌词
    2. Memory V2 记忆检索 → 搜相关记忆
    """
    meta = SongMetadata(identity=identity)

    # 1. 网易云搜索
    try:
        from music_system.service import get_service
        results = await get_service().provider.search(f"{identity.title} {identity.artist}", limit=3)
        if results:
            # 找最佳匹配（歌名 + 歌手都匹配的优先）
            best = _find_best_match(results, identity)
            if best:
                try:
                    meta.netease_song_id = int(best.get("id"))
                except (TypeError, ValueError):
                    meta.netease_song_id = None
                if meta.netease_song_id:
                    # 获取歌词
                    lyrics = await _fetch_lyrics(meta.netease_song_id)
                    meta.lyrics = lyrics
                    meta.lyrics_snippet = lyrics if (not LYRICS_SNIPPET_MAX or len(lyrics) <= LYRICS_SNIPPET_MAX) else lyrics[:LYRICS_SNIPPET_MAX]
    except Exception as e:
        logger.warning(f"网易云搜索/歌词失败: {e}")

    # 1.5 网易云风格标签
    if meta.netease_song_id:
        try:
            tags = await _fetch_song_tags(meta.netease_song_id)
            if tags:
                meta.tags = tags
        except Exception:
            pass

    # 2. Memory V2 记忆检索（扩增：歌名+歌手+风格词+情感词）
    try:
        extra_terms = getattr(meta, 'tags', []) or []
        memory_snippets = await _search_memories(identity, extra_terms=extra_terms)
        meta.memory_snippets = memory_snippets
    except Exception as e:
        logger.warning(f"记忆检索失败: {e}")

    return meta


def _find_best_match(results: list, identity: SongIdentity) -> Optional[dict]:
    """在搜索结果中找最佳匹配"""
    title_lower = identity.title.lower().strip()
    artist_lower = identity.artist.lower().strip()

    # 优先：歌名 + 歌手都匹配
    for r in results:
        r_title = r.get("name", "").lower().strip()
        r_artist = r.get("artist", "").lower().strip()
        if title_lower in r_title and artist_lower in r_artist:
            return r

    # 其次：歌名匹配
    for r in results:
        r_title = r.get("name", "").lower().strip()
        if title_lower in r_title:
            return r

    # 兜底：返回第一个
    return results[0] if results else None


async def _fetch_lyrics(song_id: int) -> str:
    """从网易云 API 获取歌词，去时间轴返回纯文本"""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                NETEASE_LYRIC_URL,
                params={"id": song_id, "lv": 1},
                headers=HEADERS,
            )
        data = resp.json()
        if data.get("code") != 200:
            return ""

        lrc = data.get("lrc", {}).get("lyric", "")
        tlyric = data.get("tlyric", {}).get("lyric", "")  # 翻译歌词

        lines = []
        for raw in [lrc, tlyric]:
            for line in raw.split("\n"):
                cleaned = re.sub(r"\[.*?\]", "", line).strip()
                if cleaned and cleaned not in lines:
                    lines.append(cleaned)
        return "\n".join(lines)
    except Exception as e:
        logger.warning(f"歌词获取失败 (song_id={song_id}): {e}")
        return ""


async def _fetch_song_tags(song_id: int) -> List[str]:
    """从网易云获取歌曲风格标签"""
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(
                f"http://music.163.com/api/song/detail",
                params={"id": song_id, "ids": f"[{song_id}]"},
                headers=HEADERS,
            )
        data = resp.json()
        songs = data.get("songs", [])
        if songs:
            song = songs[0]
            tags = song.get("tags", []) or []
            if isinstance(tags, list):
                return [t for t in tags if isinstance(t, str)][:5]
            # 有时 tags 是逗号分隔字符串
            if isinstance(tags, str) and tags:
                return [t.strip() for t in tags.split(",") if t.strip()][:5]
    except Exception:
        pass
    return []


async def _search_memories(identity: SongIdentity, extra_terms: List[str] = None) -> List[str]:
    """Retrieve attributed related experiences through the common V2 reader."""
    try:
        from memory_v2.retrieval import search_records
        terms = [identity.title, identity.artist, *(extra_terms or [])[:3]]
        records = await search_records(" ".join(terms), limit=MEMORY_TOP_K)
        return [item["content"][:MEMORY_CAP] for item in records if item["content"]]
    except Exception as exc:
        logger.debug("记忆检索不可用: %s", type(exc).__name__)
        return []


def _format_preview_summary(data: dict) -> str:
    """Build an honest acoustic summary for official preview clips without full-song structure."""
    t_start = data.get("trial_start")
    t_end = data.get("trial_end")
    range_text = ""
    if t_start is not None and t_end is not None:
        try:
            range_text = f"{int(float(t_start))}-{int(float(t_end))}s"
        except (TypeError, ValueError):
            range_text = ""
    if not range_text and data.get("duration") not in (None, "", 0):
        try:
            dur = float(data["duration"])
            if dur > 0:
                range_text = f"约 {round(dur)}s"
        except (TypeError, ValueError):
            pass
    header = (
        f"【仅官方试听片段 {range_text}，不含全曲结构】"
        if range_text
        else "【仅官方试听片段，不含全曲结构】"
    )

    facts = []
    bpm = data.get("bpm")
    key = str(data.get("key") or data.get("key_name") or "").strip()
    key_conf = data.get("key_confidence")

    bpm_part = ""
    if bpm:
        try:
            bpm_part = f"约 {round(float(bpm))} BPM"
        except (TypeError, ValueError):
            pass

    key_part = ""
    if key:
        conf_text = ""
        if key_conf is not None:
            try:
                conf_text = f"（匹配度 {float(key_conf):.2f}）"
            except (TypeError, ValueError):
                pass
        key_part = f"{key}{conf_text}"

    if bpm_part and key_part:
        facts.append(f"{bpm_part} · {key_part}")
    elif bpm_part:
        facts.append(bpm_part)
    elif key_part:
        facts.append(f"调性 {key_part}")

    texture = data.get("texture") if isinstance(data.get("texture"), dict) else {}
    harm_ratio = texture.get("harmonic_ratio")
    brightness_hz = texture.get("brightness_hz")
    if harm_ratio is not None:
        try:
            hr = float(harm_ratio)
            texture_kind = (
                "旋律主导" if hr >= 0.65
                else "节奏打击感强" if hr <= 0.42
                else "旋律与节奏均衡"
            )
            perc_pct = max(0, 100 - round(hr * 100))
            bright_text = ""
            if brightness_hz is not None:
                bright_text = f"，明亮度 {float(brightness_hz):.0f} Hz"
            facts.append(f"织体 {texture_kind}（谐音{round(hr * 100)}%/打击{perc_pct}%{bright_text}）")
        except (TypeError, ValueError):
            pass

    return f"{header}{' | '.join(facts)}"[:500]


def _read_preanalysis_json(path: str) -> Optional[dict]:
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return None
    for enc in ("utf-8", "gbk"):
        try:
            data = _json.loads(raw.decode(enc))
            if isinstance(data, dict):
                return data
        except (UnicodeDecodeError, ValueError, TypeError):
            continue
    return None


def _write_preanalysis_json(path: str, data: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        _json.dump(data, f, ensure_ascii=False, indent=1)


def _melody_cache_dir() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "melody_cache")


async def analyze_melody(
    identity: SongIdentity,
    flash_llm_func=None,
    timeout=MELODY_TIMEOUT,
    song_id: int = None,
    provider=None,
    expected_duration_sec: Optional[float] = None,
) -> dict:
    """旋律分析 v2：检查缓存 → NetEaseProvider 获取音频 → librosa 频谱分析 → Flash 总结。

    参考 eryu (MIT) 的 analyze_song.py，用 librosa 替代 basic-pitch/TensorFlow。
    song_id 由调用方传入（复用 enricher 已查到的 ID），避免重复搜索。
    """
    if not song_id:
        return {}

    cache_dir = _melody_cache_dir()
    os.makedirs(cache_dir, exist_ok=True)
    cached_result = os.path.join(cache_dir, f"{song_id}_preanalysis.json")
    cached_preview: Optional[dict] = None

    if os.path.exists(cached_result):
        cached_data = _read_preanalysis_json(cached_result)
        if cached_data:
            if not is_preview_melody(cached_data):
                logger.info(f"旋律分析缓存命中: {identity.display_name}")
                return await _extract_melody_data(cached_data, identity, flash_llm_func)
            cached_preview = cached_data

    async def _finish_with_preview(preview_data: dict) -> dict:
        preview_data["is_preview"] = True
        preview_data["preview_checked_at"] = time.time()
        try:
            _write_preanalysis_json(cached_result, preview_data)
        except OSError:
            pass
        return await _extract_melody_data(preview_data, identity, flash_llm_func)

    # 1. 获取音频地址（复用音乐中枢隔离会话，区分试听与全曲）
    try:
        if provider is None:
            from music_system.service import get_service
            active_provider = get_service().provider
        else:
            active_provider = provider
        audio_info = await active_provider.audio_track(str(song_id))
    except Exception as e:
        logger.warning(f"获取音频地址失败 (song_id={song_id}): {e}")
        audio_info = None

    url = audio_info.get("url") if isinstance(audio_info, dict) else None
    if not url:
        if cached_preview:
            logger.info(f"全曲暂不可用，复用官方试听缓存: {identity.display_name}")
            return await _finish_with_preview(cached_preview)
        logger.warning(f"audio_track 返回空: song_id={song_id}")
        return {}

    raw_is_preview = audio_info.get("is_preview")
    if raw_is_preview is True and cached_preview:
        logger.info(f"旋律分析试听缓存命中: {identity.display_name}")
        return await _finish_with_preview(cached_preview)

    if raw_is_preview is None and expected_duration_sec is None:
        try:
            song_info = await active_provider.song(str(song_id))
            if isinstance(song_info, dict) and song_info.get("duration"):
                raw_dur = float(song_info["duration"])
                if raw_dur > 0:
                    expected_duration_sec = raw_dur / 1000.0 if raw_dur > 1000 else raw_dur
        except Exception:
            pass

    # 2. 下载音频
    try:
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=True, trust_env=False) as client:
            resp = await client.get(url)
            audio_bytes = resp.content
        if not audio_bytes or len(audio_bytes) < 10000:
            logger.warning(f"音频下载过短或为空: {len(audio_bytes) if audio_bytes else 0} bytes")
            return await _finish_with_preview(cached_preview) if cached_preview else {}
    except Exception as e:
        logger.warning(f"音频下载失败: {e}")
        return await _finish_with_preview(cached_preview) if cached_preview else {}

    # 3. 写音频到 cache_dir/{song_id}.mp3 → 调用 analyze_song.py（librosa 子进程）
    audio_path = os.path.join(cache_dir, f"{song_id}.mp3")
    data: Optional[dict] = None
    try:
        if cached_preview and os.path.exists(cached_result):
            # 升级全曲前先移除旧试听缓存，避免子进程失败时误读旧文件为全曲结果
            try:
                os.unlink(cached_result)
            except OSError:
                pass

        with open(audio_path, "wb") as f:
            f.write(audio_bytes)

        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "analyze_song.py")

        proc = await asyncio.create_subprocess_exec(
            sys.executable, script, str(song_id), identity.title, identity.artist, cache_dir,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        await asyncio.wait_for(proc.wait(), timeout=timeout)

        if os.path.exists(cached_result):
            data = _read_preanalysis_json(cached_result)
    except asyncio.TimeoutError:
        logger.warning(f"旋律分析超时: {identity.display_name}")
    except Exception as e:
        logger.warning(f"旋律分析失败: {e}")
    finally:
        try:
            os.unlink(audio_path)
        except Exception:
            pass

    if not data:
        if cached_preview:
            return await _finish_with_preview(cached_preview)
        return {}

    if raw_is_preview is True:
        resolved_is_preview = True
    elif raw_is_preview is False:
        resolved_is_preview = False
    else:
        resolved_is_preview = _is_unverified_outer_clip(data, expected_duration_sec)

    if resolved_is_preview:
        data["is_preview"] = True
        data["preview_checked_at"] = time.time()
        if audio_info.get("trial_start") is not None:
            data["trial_start"] = audio_info["trial_start"]
        if audio_info.get("trial_end") is not None:
            data["trial_end"] = audio_info["trial_end"]
        data["structure_summary"] = _format_preview_summary(data)
    else:
        data["is_preview"] = False
        data.pop("trial_start", None)
        data.pop("trial_end", None)
        data.pop("preview_checked_at", None)

    try:
        _write_preanalysis_json(cached_result, data)
    except OSError as e:
        logger.warning(f"旋律缓存写入失败: {e}")

    return await _extract_melody_data(data, identity, flash_llm_func)


async def _extract_melody_data(data: dict, identity: SongIdentity, flash_llm_func=None) -> dict:
    """从 analyze_song.py 的输出提取结构化数据 + Flash 总结"""
    bpm = data.get("bpm")
    key = data.get("key", "")
    segments = data.get("segments", [])
    is_preview = bool(data.get("is_preview"))
    result = {"bpm": bpm, "key": key, "energy_segments": segments}
    for extra_key in ("key_confidence", "climax_sec", "climax_ratio", "structure", "texture", "structure_summary"):
        if data.get(extra_key) not in (None, "", []):
            result[extra_key] = data[extra_key]
    if "is_preview" in data:
        result["is_preview"] = is_preview
    for trial_key in ("trial_start", "trial_end"):
        if data.get(trial_key) is not None:
            result[trial_key] = data[trial_key]
    if is_preview and data.get("preview_checked_at") is not None:
        result["preview_checked_at"] = data["preview_checked_at"]

    if is_preview:
        structure_note = _format_preview_summary(data)
        result["structure_summary"] = structure_note
    else:
        structure_note = str(data.get("structure_summary") or "").strip()

    if flash_llm_func:
        if is_preview:
            prompt = (
                f"《{identity.title}》- {identity.artist} 的音频分析结果：\n"
                "注意：以下仅基于官方试听片段，不是全曲结构。\n"
                f"BPM: {bpm or '?'} | 调性: {key or '?'}\n"
                + (f"片段特征: {structure_note}\n" if structure_note else "")
                + "请用1-2句话描述这段试听呈现出的旋律特征和情绪氛围，不要推断未听到的全曲段落或高潮。"
            )
            prefix = (
                structure_note[:structure_note.index("】") + 1]
                if structure_note.startswith("【") and "】" in structure_note
                else "【仅官方试听片段，不含全曲结构】"
            )
        else:
            seg_text = ", ".join(
                f"{s['start']:.0f}s-{s['end']:.0f}s E={s['avgEnergy']:.2f}"
                for s in (segments or [])[:6]
            )
            prompt = (
                f"《{identity.title}》- {identity.artist} 的音频分析结果：\n"
                f"BPM: {bpm or '?'} | 调性: {key or '?'}\n"
                + (f"结构分析: {structure_note}\n" if structure_note else "")
                + (f"能量曲线: {seg_text}\n" if seg_text else "")
                + "请用1-2句话描述这首歌的旋律特征和情绪氛围。"
            )
            prefix = ""
        try:
            summary = await flash_llm_func(prompt)
            text = summary.strip() if summary else ""
            if text:
                if is_preview and prefix and not text.startswith("【仅官方试听片段"):
                    text = f"{prefix}{text}"
                result["melody_summary"] = text
            else:
                result["melody_summary"] = structure_note[:500] if structure_note else ""
        except Exception:
            result["melody_summary"] = structure_note[:500] if structure_note else ""
    elif structure_note:
        result["melody_summary"] = structure_note[:500]
    return result
