"""Deterministic outbound PII redaction and master privacy switch helpers."""
from __future__ import annotations

import copy
import ipaddress
import re
from typing import Any


_DATA_URL_SPAN_RE = re.compile(
    r"data:(?:image|audio)/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/=]+",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")
_SK_SECRET_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")
_GOOGLE_API_KEY_RE = re.compile(r"(?<![A-Za-z0-9_-])AIza[0-9A-Za-z_-]{20,}(?![A-Za-z0-9_-])")
_GOOGLE_OAUTH_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_.-])ya29\.[0-9A-Za-z._-]{20,}(?![A-Za-z0-9_.-])")
_GOOGLE_REFRESH_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_/-])1//[0-9A-Za-z_-]{20,}(?![A-Za-z0-9_-])")
_GITHUB_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})(?![A-Za-z0-9_-])"
)
_KV_SECRET_RE = re.compile(
    r'''(?i)(["']?(?:api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token|auth[_-]?token|session[_-]?token|client[_-]?secret|private[_-]?key|secret|password|authorization)["']?\s*[:=]\s*)'''
    r'''(?:"([^"\r\n{}\[\]]{4,})"|'([^'\r\n{}\[\]]{4,})'|([^\s,;&"'{}\[\]]{4,}))'''
)
_WIN_PATH_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])[A-Z]:\\(?:[^\s\"'<>`）)\]}，。；、]+)"
    r"|(?<![A-Za-z0-9_])[A-Z]:/(?:Users|Desktop|Documents|Downloads|AppData|ProgramData|MIRROW)[^\s\"'<>`）)\]}，。；、]*"
)
_CN_ID_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])([1-8]\d{5}(?:19\d{2}|20[0-2]\d)(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx])(?![A-Za-z0-9_.-])"
)
_CN_PHONE_RE = re.compile(
    r"(?<![A-Za-z0-9_.+/#-])(?:\+?86[-\s]?)?(1[3-9]\d{9})(?![A-Za-z0-9_./-])"
)
_PHONE_PREFIX_GUARD_RE = re.compile(
    r"(?:id|ts|time|mid|uid|pid|tid|hash|code|order|msg|key|port|version|ver)\s*[:=_#-]?\s*$",
    re.IGNORECASE,
)
_BANK_CARD_RE = re.compile(
    r"(?<![A-Za-z0-9_./#=-])((?:62|4\d|5\d|35|37)\d{2}(?:[-\s]?\d{4}){3}(?:[-\s]?\d{1,3})?)(?![A-Za-z0-9_./=-])"
)
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})(?![A-Za-z0-9._%+-])"
)
_GPS_PAIR_RE = re.compile(
    r"(?<![\d.])(-?(?:90(?:\.0+)?|[1-8]?\d\.\d{4,}))\s*,\s*(-?(?:180(?:\.0+)?|(?:1[0-7]\d|[1-9]?\d)\.\d{4,}))(?![\d.])"
)
_IPV4_RE = re.compile(r"(?<![vV\d.])((?:\d{1,3}\.){3}\d{1,3})(?![\d.])")

_DELIVERY_BRANCH_RE = re.compile(
    r"\s*[（(][^（）()\r\n]{1,30}"
    r"(?:店|广场|路|街|大道|巷|站|中心|大厦|城|园|区|馆|号|分店|旗舰|总店|万达|银泰|天街|荟聚|吾悦|校区|医院|机场|高铁|商业|购物|百货|奥莱)"
    r"[^（）()\r\n]{0,12}[）)]\s*$"
)


def privacy_flag(name: str) -> bool:
    """Return True only when both the master switch and the named rule are enabled."""
    try:
        from .trusted_media import get_privacy_protection

        policy = get_privacy_protection()
        return bool(policy.enabled and getattr(policy, name, False))
    except Exception:
        return True


def _redact_kv_secret(match: re.Match) -> str:
    value = match.group(2) or match.group(3) or match.group(4) or ""
    if value.startswith("[") and value.endswith("]"):
        return match.group(0)
    return f"{match.group(1)}[凭据已隐藏]"


def _redact_phone(text: str) -> str:
    def _replace(match: re.Match) -> str:
        prefix = text[max(0, match.start() - 16):match.start()]
        if _PHONE_PREFIX_GUARD_RE.search(prefix):
            return match.group(0)
        return "[手机号已隐藏]"

    return _CN_PHONE_RE.sub(_replace, text)


def _redact_bank_card(match: re.Match) -> str:
    digits = re.sub(r"\D", "", match.group(1))
    if not 16 <= len(digits) <= 19:
        return match.group(0)
    return "[卡号已隐藏]"


def _redact_email(match: re.Match) -> str:
    value = match.group(1)
    domain = value.rsplit("@", 1)[-1].lower()
    if domain in {"example.com", "example.org", "example.net"} or domain.endswith(
        (".invalid", ".example", ".test", ".localhost")
    ):
        return value
    return "[邮箱已隐藏]"


def _redact_gps(match: re.Match) -> str:
    try:
        lat = float(match.group(1))
        lng = float(match.group(2))
    except ValueError:
        return match.group(0)
    if -90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0:
        return "[坐标已隐藏]"
    return match.group(0)


def _redact_private_ipv4(match: re.Match) -> str:
    raw = match.group(1)
    try:
        addr = ipaddress.IPv4Address(raw)
    except ValueError:
        return raw
    if addr.is_private or addr.is_loopback or addr.is_link_local:
        return "[内网IP已隐藏]"
    return raw


def _redact_segment(text: str) -> str:
    text = _BEARER_RE.sub("Bearer [凭据已隐藏]", text)
    text = _SK_SECRET_RE.sub("[凭据已隐藏]", text)
    text = _GOOGLE_API_KEY_RE.sub("[凭据已隐藏]", text)
    text = _GOOGLE_OAUTH_TOKEN_RE.sub("[凭据已隐藏]", text)
    text = _GOOGLE_REFRESH_TOKEN_RE.sub("[凭据已隐藏]", text)
    text = _GITHUB_TOKEN_RE.sub("[凭据已隐藏]", text)
    text = _KV_SECRET_RE.sub(_redact_kv_secret, text)
    text = _WIN_PATH_RE.sub("[本地路径]", text)
    text = _CN_ID_RE.sub("[证件号已隐藏]", text)
    text = _redact_phone(text)
    text = _BANK_CARD_RE.sub(_redact_bank_card, text)
    text = _EMAIL_RE.sub(_redact_email, text)
    text = _GPS_PAIR_RE.sub(_redact_gps, text)
    text = _IPV4_RE.sub(_redact_private_ipv4, text)
    return text


def redact_outbound_text(text: str, *, force: bool = False) -> str:
    """Mask high-risk PII in outbound prompt text without altering data URLs."""
    if not isinstance(text, str) or not text:
        return text or ""
    if not force and not privacy_flag("outbound_pii_redact"):
        return text
    if "data:" not in text.lower():
        return _redact_segment(text)

    parts: list[str] = []
    last = 0
    for match in _DATA_URL_SPAN_RE.finditer(text):
        if match.start() > last:
            parts.append(_redact_segment(text[last:match.start()]))
        parts.append(match.group(0))
        last = match.end()
    if last < len(text):
        parts.append(_redact_segment(text[last:]))
    return "".join(parts)


def redact_outbound_messages(messages: list[dict[str, Any]], *, force: bool = False) -> list[dict[str, Any]]:
    """Return a copy of messages with outbound text PII redacted."""
    if not isinstance(messages, list):
        return messages
    if not force and not privacy_flag("outbound_pii_redact"):
        return messages

    copied = copy.deepcopy(messages)
    for message in copied:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, str):
            message["content"] = redact_outbound_text(content, force=force)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                    part["text"] = redact_outbound_text(part["text"], force=force)
    return copied


def strip_delivery_branch_name(merchant: str, *, force: bool = False) -> str:
    """Strip parenthetical branch/road qualifiers for model-facing delivery views."""
    raw = str(merchant or "").strip()
    if not raw:
        return ""
    if not force and not privacy_flag("mask_delivery_branch"):
        return raw
    stripped = _DELIVERY_BRANCH_RE.sub("", raw).strip()
    return stripped or raw


__all__ = [
    "privacy_flag",
    "redact_outbound_messages",
    "redact_outbound_text",
    "strip_delivery_branch_name",
]
