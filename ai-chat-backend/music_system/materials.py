"""Cached song material keyed by provider ID; repeated cards do not call an LLM."""
from __future__ import annotations

import json
import re
import asyncio
import time
from pathlib import Path

from music_cochlea.enricher import (
    PREVIEW_UPGRADE_COOLDOWN_SECONDS,
    is_preview_melody,
    preview_upgrade_due,
)
from .service import get_service

LYRICS_EXCERPT_MAX = 1200
MELODY_SUMMARY_MAX = 500
_analysis_tasks: dict[str, asyncio.Task] = {}


def lyric_excerpt(value: str, limit: int = LYRICS_EXCERPT_MAX) -> str:
    """Remove LRC clocks/duplicates and keep a bounded context attachment."""
    lines: list[str] = []
    for raw in str(value or "").splitlines():
        clean = re.sub(r"\[[^\]]*\]", "", raw).strip()
        if not clean or clean in lines:
            continue
        lines.append(clean)
        if len("\n".join(lines)) >= limit:
            break
    return "\n".join(lines)[:limit].rstrip()


def _objective_summary(data: dict) -> str:
    if data.get("is_preview"):
        from music_cochlea.enricher import _format_preview_summary
        return _format_preview_summary(data)[:MELODY_SUMMARY_MAX]
    structured = str(data.get("structure_summary") or "").strip()
    if structured:
        return structured[:MELODY_SUMMARY_MAX]
    bpm = data.get("bpm")
    key = str(data.get("key") or data.get("key_name") or "").strip()
    segments = data.get("segments") or data.get("energy_segments") or []
    if isinstance(segments, str):
        try:
            segments = json.loads(segments)
        except (TypeError, ValueError):
            segments = []
    energies = [float(item.get("avgEnergy")) for item in segments if isinstance(item, dict) and item.get("avgEnergy") is not None]
    facts = []
    if bpm:
        try:
            facts.append(f"约 {round(float(bpm))} BPM")
        except (TypeError, ValueError):
            pass
    if key:
        facts.append(f"调性 {key}")
    if len(energies) >= 2:
        first = sum(energies[:max(1, len(energies) // 3)]) / max(1, len(energies) // 3)
        last_count = max(1, len(energies) // 3)
        last = sum(energies[-last_count:]) / last_count
        if last > first * 1.35:
            facts.append("截取段落的能量整体向后抬升")
        elif first > last * 1.35:
            facts.append("截取段落的能量整体向后收束")
        else:
            facts.append("截取段落的能量相对平稳")
    return "；".join(facts)[:MELODY_SUMMARY_MAX]


def _needs_melody_analysis(
    record: dict | None,
    *,
    now: float | None = None,
    cooldown_seconds: float = PREVIEW_UPGRADE_COOLDOWN_SECONDS,
    auth_updated_at: float = 0.0,
) -> bool:
    record = record or {}
    if not str(record.get("melody_summary") or "").strip():
        return True
    if not is_preview_melody(record):
        return False
    return preview_upgrade_due(
        record.get("preview_checked_at"),
        now=now,
        cooldown_seconds=cooldown_seconds,
        auth_updated_at=auth_updated_at,
    )


def _legacy(song_id: str) -> dict:
    try:
        from music_cochlea.cache import SongCache
        row = SongCache().get_meta_by_netease_id(int(song_id)) or {}
        if not row:
            return {}
        summary = row.get("melody_summary") or _objective_summary(row)
        res = {
            "lyrics": row.get("lyrics") or row.get("lyrics_snippet") or "",
            "melody_summary": summary,
            "bpm": row.get("bpm"),
            "key": row.get("key_name") or "",
            "energy_segments": row.get("energy_segments") or "",
        }
        if summary:
            res["is_preview"] = is_preview_melody(
                {"is_preview": bool(row.get("melody_is_preview")), "melody_summary": summary}
            )
            if res["is_preview"] and row.get("preview_checked_at") is not None:
                res["preview_checked_at"] = row.get("preview_checked_at")
        return res
    except Exception:
        return {}


def _preanalysis(song_id: str) -> dict:
    from music_cochlea.enricher import _melody_cache_dir
    path = Path(_melody_cache_dir()) / f"{int(song_id)}_preanalysis.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    res = {
        "bpm": data.get("bpm"),
        "key": data.get("key") or "",
        "climax_sec": data.get("climax_sec"),
        "structure": data.get("structure") or [],
        "texture": data.get("texture") or {},
        "energy_segments": data.get("segments") or [],
        "melody_summary": _objective_summary(data),
    }
    if "is_preview" in data or res["melody_summary"]:
        res["is_preview"] = is_preview_melody(
            {
                "is_preview": data.get("is_preview"),
                "melody_summary": res["melody_summary"],
                "structure_summary": data.get("structure_summary") or "",
            }
        )
    for trial_key in ("trial_start", "trial_end"):
        if data.get(trial_key) is not None:
            res[trial_key] = data[trial_key]
    if res.get("is_preview") and data.get("preview_checked_at") is not None:
        res["preview_checked_at"] = data["preview_checked_at"]
    return res


def project(song: dict, material: dict | None) -> dict:
    material = material or {}
    excerpt = lyric_excerpt(material.get("lyrics") or material.get("lyrics_excerpt") or "")
    melody = str(material.get("melody_summary") or "")[:MELODY_SUMMARY_MAX]
    return {
        **song,
        "lyrics_available": bool(excerpt),
        "lyrics_excerpt": excerpt,
        "melody_summary": melody,
        "material_status": "ready" if excerpt and melody else "partial" if excerpt or melody else "missing",
    }


async def prepare(song: dict, *, analyze: bool = False) -> dict:
    """Prepare lyrics immediately and optionally run objective audio analysis.

    Audio analysis never calls an LLM.  Long analysis is only requested by a
    background lifecycle task; card creation can return with a truthful partial
    material receipt instead of blocking the conversation.
    """
    service = get_service()
    song_id = str(song["id"])
    result = {"song": song, **(service.store.material(song_id) or {})}
    legacy = _legacy(song_id)
    preanalysis = _preanalysis(song_id)
    for source in (legacy, preanalysis):
        for key, value in source.items():
            if value not in (None, "", []) and result.get(key) in (None, "", []):
                result[key] = value
    for source in (legacy, preanalysis):
        if (
            source.get("is_preview") is False
            and not is_preview_melody(source)
            and bool(str(source.get("melody_summary") or "").strip())
            and is_preview_melody(result)
        ):
            for key, value in source.items():
                if value not in (None, "", []):
                    result[key] = value
            result["is_preview"] = False
            result.pop("trial_start", None)
            result.pop("trial_end", None)
            result.pop("preview_checked_at", None)
    if not str(result.get("lyrics") or "").strip():
        def fetch():
            from pyncm.apis import track
            payload = track.GetTrackLyrics(int(song_id))
            lyrics = (payload.get("lrc") or {}).get("lyric") or ""
            translation = (payload.get("tlyric") or {}).get("lyric") or ""
            return lyrics + ("\n" + translation if translation else "")
        try:
            result["lyrics"] = await service.provider._call(fetch)
            result["source"] = "网易云歌词接口"
        except Exception:
            try:
                from music_cochlea.enricher import _fetch_lyrics
                result["lyrics"] = await _fetch_lyrics(int(song_id))
                if result["lyrics"]:
                    result["source"] = "网易云公开歌词接口"
            except Exception:
                result["lyrics"] = ""
    auth_at = float(getattr(service.provider, "_last_login_at", 0.0) or 0.0)
    if analyze and _needs_melody_analysis(result, auth_updated_at=auth_at):
        had_preview = is_preview_melody(result)
        expected_duration_sec = None
        if song.get("duration") not in (None, "", 0):
            try:
                raw_dur = float(song["duration"])
                if raw_dur > 0:
                    expected_duration_sec = raw_dur / 1000.0 if raw_dur > 1000 else raw_dur
            except (TypeError, ValueError):
                expected_duration_sec = None
        try:
            from music_cochlea.enricher import analyze_melody
            from music_cochlea.models import SongIdentity
            identity = SongIdentity(title=song.get("name") or "", artist=song.get("artist") or "")
            analyzed = await analyze_melody(
                identity,
                song_id=int(song_id),
                provider=service.provider,
                expected_duration_sec=expected_duration_sec,
            )
            if isinstance(analyzed, dict) and analyzed:
                result.update({key: value for key, value in analyzed.items() if value not in (None, "", [])})
                new_summary = str(analyzed.get("melody_summary") or _objective_summary(analyzed) or "").strip()
                if analyzed.get("is_preview") is False and new_summary and not is_preview_melody(analyzed, new_summary):
                    result["is_preview"] = False
                    result.pop("trial_start", None)
                    result.pop("trial_end", None)
                    result.pop("preview_checked_at", None)
                    result["melody_summary"] = new_summary
                elif is_preview_melody(analyzed, new_summary) or is_preview_melody(result):
                    result["is_preview"] = True
                    result["melody_summary"] = new_summary or str(result.get("melody_summary") or "")
                    result["preview_checked_at"] = analyzed.get("preview_checked_at") or time.time()
                else:
                    result["melody_summary"] = new_summary
            elif had_preview:
                result["is_preview"] = True
                result["preview_checked_at"] = time.time()
        except Exception:
            # Lyrics and identity remain valid material even when audio is not obtainable.
            if had_preview:
                result["is_preview"] = True
                result["preview_checked_at"] = time.time()
    result["lyrics_excerpt"] = lyric_excerpt(result.get("lyrics") or "")
    result["melody_summary"] = str(result.get("melody_summary") or "")[:MELODY_SUMMARY_MAX]
    if result.get("lyrics") or result.get("melody_summary"):
        service.store.save_material(song_id, result)
    return result


def schedule_analysis(song: dict) -> bool:
    """Start one deduplicated objective analysis task and return pending state."""
    song_id = str(song.get("id") or "")
    if not song_id:
        return False
    service = get_service()
    cached = service.store.material(song_id) or {}
    auth_at = float(getattr(service.provider, "_last_login_at", 0.0) or 0.0)
    if not _needs_melody_analysis(cached, auth_updated_at=auth_at):
        return False
    existing = _analysis_tasks.get(song_id)
    if existing and not existing.done():
        return True

    async def run() -> None:
        await prepare(song, analyze=True)

    task = asyncio.create_task(run())
    _analysis_tasks[song_id] = task
    def finished(completed: asyncio.Task, sid: str = song_id) -> None:
        _analysis_tasks.pop(sid, None)
        if completed.cancelled():
            return
        try:
            completed.result()
        except Exception:
            # Optional material remains partial; playback/share facts are untouched.
            pass
    task.add_done_callback(finished)
    return True


def analysis_pending(song_id: str) -> bool:
    task = _analysis_tasks.get(str(song_id))
    return bool(task and not task.done())


async def stop() -> None:
    tasks = list(_analysis_tasks.values())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    _analysis_tasks.clear()
