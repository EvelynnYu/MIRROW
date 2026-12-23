"""Short K-facing prose; identities and selection reasons stay in audit."""
import re

_THIRD_PERSON_K_RE = re.compile(
    r"(?<![A-Za-z0-9_])K\s*(?=(?:的|在|已|会|与|向|对|给|玩|看|写|说|想|把|发|记|留|[，。！？、；])|$)"
)
_PREPOSITION_K_RE = re.compile(
    r"(?<=[向给对找让任陪被和跟])K(?![A-Za-z0-9_])"
)


def _humanize_progress_text(text: str) -> str:
    cleaned = str(text or "").strip().rstrip("。")
    cleaned = _THIRD_PERSON_K_RE.sub("你", cleaned)
    cleaned = _PREPOSITION_K_RE.sub("你", cleaned)
    return cleaned


def _format_time_anchor(item):
    created_at = str(item.get("created_at") or "").strip()
    updated_at = str(item.get("updated_at") or "").strip()
    if not created_at and not updated_at:
        return ""
    from context_builder.provider_event_humanizer import format_local_clock

    created_clock = (format_local_clock(created_at, seconds=False) or created_at) if created_at else ""
    updated_clock = (format_local_clock(updated_at, seconds=False) or updated_at) if updated_at else ""
    if created_clock and updated_clock and updated_clock != created_clock:
        return f"（记于 {created_clock}，更新于 {updated_clock}）"
    if created_clock:
        return f"（记于 {created_clock}）"
    if updated_clock:
        return f"（更新于 {updated_clock}）"
    return ""


def concern_line(item, *, fading=False):
    text = str(item.get("content") or "").strip()
    progress = str(item.get('latest_progress') or '').strip()
    if progress:
        # The old sentence remains an exact tool reference, explicitly historical.
        if item.get('progress_source_current'):
            from context_builder.provider_event_humanizer import format_local_clock

            clock = format_local_clock(item.get('fact_confirmed_at') or '', seconds=False)
            prog = _humanize_progress_text(progress)
            note = f"（{clock} 确认进展：{prog}）" if clock else f"（确认进展：{prog}）"
            text = f"{text}{note}"
        else:
            text = f"{text}（之前记下的近况原话已变动或暂不可核对）"
    text = f"{text}{_format_time_anchor(item)}"
    return f"- {text}" + ("（很久没再留意，正慢慢淡出）" if fading else "")
