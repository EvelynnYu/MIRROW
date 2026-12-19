"""Official Google AI Studio & Vertex AI main-chat auth and shared credit ledger.

Both channels draw from the same Google Cloud / Developer Program credit pool.
Google provides no live REST API for remaining promotional credits, so this
module persists a manually calibrated actual balance and deducts tracked token
usage across both ``google_aistudio_official`` and ``google_vertex_official``.
"""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import time
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
import httpx

from .official_openai import configured_proxy

BEIJING = timezone(timedelta(hours=8))

AISTUDIO_STATION_ID = "google_aistudio_official"
VERTEX_STATION_ID = "google_vertex_official"
OFFICIAL_STATION_IDS = (AISTUDIO_STATION_ID, VERTEX_STATION_ID)

AISTUDIO_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
AISTUDIO_KEY_ENV = "GOOGLE_AISTUDIO_API_KEY"
VERTEX_PROJECT_ENV = "GOOGLE_VERTEX_PROJECT_ID"
VERTEX_LOCATION_ENV = "GOOGLE_VERTEX_LOCATION"
VERTEX_CREDENTIALS_ENV = "GOOGLE_VERTEX_CREDENTIALS_PATH"

CARBON_PRICING = {
    "model": "gemini-4-carbon",
    "input_per_m": 4.0,
    "cached_input_per_m": 0.20,
    "output_per_m": 20.0,
}

HELIUM_PRICING = {
    "model": "gemini-helium",
    "input_per_m": 1.50,
    "cached_input_per_m": 0.075,
    "output_per_m": 7.50,
}


def pricing_for_model(model: str = "") -> dict[str, Any]:
    """Return official per-1M-token USD tariffs for the selected Google model."""
    return HELIUM_PRICING if "helium" in str(model or "").lower() else CARBON_PRICING

LEDGER_PATH = Path(__file__).resolve().parents[1] / "data" / "google_credit_ledger.json"
_BACKEND_ROOT = Path(__file__).resolve().parents[1]
_LEDGER_LOCK = threading.RLock()

LIMIT_REASON = "google_credit_limit_reached"
LIMIT_MESSAGE = "Google 官方赠金预估余额已触及保护下限，请核对实际余额后调整或切换线路"

_DEFAULT_LEDGER = {
    "actual_balance_usd": None,
    "calibrated_at": "",
    "reserve_usd": 0.5,
    "hard_stop_enabled": True,
    "note": "",
    "updated_at": "",
}


class GoogleCreditLimitReached(RuntimeError):
    def __init__(self, message: str = LIMIT_MESSAGE):
        super().__init__(message)


def now_iso() -> str:
    return datetime.now(BEIJING).isoformat(timespec="milliseconds")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _env_map(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


def vertex_location(env: Mapping[str, str] | None = None) -> str:
    raw = str(_env_map(env).get(VERTEX_LOCATION_ENV) or "global").strip()
    if not raw:
        return "global"
    if not re.fullmatch(r"[a-z0-9-]+", raw):
        return ""
    return raw


def _vertex_project(env: Mapping[str, str] | None = None) -> str:
    raw = str(_env_map(env).get(VERTEX_PROJECT_ENV) or "").strip()
    if not raw or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9:._-]{1,127}", raw):
        return ""
    return raw


def vertex_openai_base_url(env: Mapping[str, str] | None = None) -> str:
    project = _vertex_project(env)
    location = vertex_location(env)
    if not project or not location:
        return ""
    if location == "global":
        return f"https://aiplatform.googleapis.com/v1/projects/{project}/locations/global/endpoints/openapi"
    return f"https://{location}-aiplatform.googleapis.com/v1/projects/{project}/locations/{location}/endpoints/openapi"


def resolve_vertex_credentials_path(env: Mapping[str, str] | None = None) -> Path | None:
    raw = str(_env_map(env).get(VERTEX_CREDENTIALS_ENV) or "").strip()
    if not raw:
        return None
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = _BACKEND_ROOT / candidate
    return candidate


def load_vertex_service_account(env: Mapping[str, str] | None = None) -> dict[str, str]:
    path = resolve_vertex_credentials_path(env)
    if path is None or not path.is_file():
        raise ValueError("Vertex AI 服务账号密钥文件未配置或不存在")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("Vertex AI 服务账号密钥 JSON 无法读取") from exc
    if not isinstance(data, dict):
        raise ValueError("Vertex AI 服务账号密钥格式无效")
    client_email = str(data.get("client_email") or "").strip()
    private_key = str(data.get("private_key") or "").strip()
    token_uri = str(data.get("token_uri") or "https://oauth2.googleapis.com/token").strip()
    private_key_id = str(data.get("private_key_id") or "").strip()
    if not client_email or "BEGIN" not in private_key or "PRIVATE KEY" not in private_key:
        raise ValueError("Vertex AI 服务账号密钥缺少有效的 client_email 或 private_key")
    if not token_uri.startswith("https://"):
        raise ValueError("Vertex AI token_uri 必须使用 HTTPS")
    account = {
        "client_email": client_email,
        "private_key": private_key,
        "token_uri": token_uri,
    }
    if private_key_id:
        account["private_key_id"] = private_key_id
    return account


def vertex_credential_state(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    source = _env_map(env)
    missing: list[str] = []
    if not _vertex_project(source):
        missing.append(VERTEX_PROJECT_ENV)
    location = vertex_location(source)
    if not location:
        missing.append(VERTEX_LOCATION_ENV)
    try:
        load_vertex_service_account(source)
    except ValueError:
        missing.append(VERTEX_CREDENTIALS_ENV)
    return {
        "ready": not missing,
        "missing": tuple(missing),
        "location": location or "global",
    }


def build_service_account_jwt(account: Mapping[str, str], *, now: float | None = None) -> str:
    iat = int(time.time() if now is None else now)
    exp = iat + 3600
    token_uri = str(account.get("token_uri") or "https://oauth2.googleapis.com/token").strip()
    header: dict[str, str] = {"alg": "RS256", "typ": "JWT"}
    if account.get("private_key_id"):
        header["kid"] = str(account["private_key_id"])
    payload = {
        "iss": str(account["client_email"]),
        "scope": "https://www.googleapis.com/auth/cloud-platform",
        "aud": token_uri,
        "iat": iat,
        "exp": exp,
    }
    signing_input = (
        _b64url(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8"))
        + "."
        + _b64url(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    )
    key = serialization.load_pem_private_key(str(account["private_key"]).encode("utf-8"), password=None)
    signature = key.sign(signing_input.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    return f"{signing_input}.{_b64url(signature)}"


class VertexBearerAuth(httpx.Auth):
    """Attach and refresh short-lived Google OAuth Bearer tokens for Vertex AI."""

    def __init__(
        self,
        *,
        credentials_loader: Callable[[], dict[str, str]] | None = None,
        token_client_factory: Callable[[str], httpx.AsyncClient] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._credentials_loader = credentials_loader or load_vertex_service_account
        self._token_client_factory = token_client_factory
        self._clock = clock
        self._lock = asyncio.Lock()
        self._access_token = ""
        self._expires_at = 0.0

    async def _get_token(self, *, force_refresh: bool = False) -> str:
        if not force_refresh and self._access_token and (self._expires_at - self._clock()) > 300:
            return self._access_token
        async with self._lock:
            if not force_refresh and self._access_token and (self._expires_at - self._clock()) > 300:
                return self._access_token
            account = self._credentials_loader()
            now = self._clock()
            assertion = build_service_account_jwt(account, now=now)
            token_uri = str(account.get("token_uri") or "https://oauth2.googleapis.com/token").strip()
            client = (
                self._token_client_factory(token_uri)
                if self._token_client_factory is not None
                else httpx.AsyncClient(
                    timeout=httpx.Timeout(20.0, connect=10.0),
                    proxy=configured_proxy(token_uri),
                    trust_env=False,
                )
            )
            async with client:
                response = await client.post(
                    token_uri,
                    data={
                        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                        "assertion": assertion,
                    },
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )
                response.raise_for_status()
                body = response.json()
            token = str(body.get("access_token") or "").strip()
            if not token:
                raise ValueError("Vertex AI OAuth 返回缺少 access_token")
            try:
                expires_in = float(body.get("expires_in") or 3600)
            except (TypeError, ValueError):
                expires_in = 3600.0
            self._access_token = token
            self._expires_at = now + max(60.0, expires_in)
            return token

    async def async_auth_flow(self, request: httpx.Request):
        token = await self._get_token()
        request.headers["Authorization"] = f"Bearer {token}"
        response = yield request
        if response.status_code == 401:
            token = await self._get_token(force_refresh=True)
            request.headers["Authorization"] = f"Bearer {token}"
            yield request


def _clean_usd(value: Any, *, allow_none: bool = False) -> float | None:
    if value is None:
        if allow_none:
            return None
        raise ValueError("金额不能为空")
    if isinstance(value, bool):
        raise ValueError("金额格式无效")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("金额格式无效") from exc
    if not math.isfinite(number) or number < 0 or number > 100000:
        raise ValueError("金额需在 0 到 100000 美元之间")
    return round(number, 6)


def load_ledger(path: Path | None = None) -> dict[str, Any]:
    target = Path(path) if path is not None else LEDGER_PATH
    with _LEDGER_LOCK:
        result = dict(_DEFAULT_LEDGER)
        if not target.is_file():
            return result
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return result
        if not isinstance(raw, dict):
            return result
        try:
            result["actual_balance_usd"] = _clean_usd(raw.get("actual_balance_usd"), allow_none=True)
        except ValueError:
            result["actual_balance_usd"] = None
        try:
            reserve = _clean_usd(raw.get("reserve_usd"), allow_none=False)
            result["reserve_usd"] = 0.5 if reserve is None else reserve
        except ValueError:
            result["reserve_usd"] = 0.5
        result["calibrated_at"] = str(raw.get("calibrated_at") or "") if result["actual_balance_usd"] is not None else ""
        result["hard_stop_enabled"] = bool(raw.get("hard_stop_enabled", True))
        result["note"] = str(raw.get("note") or "")[:120]
        result["updated_at"] = str(raw.get("updated_at") or "")
        return result


def save_ledger(data: Mapping[str, Any], path: Path | None = None) -> dict[str, Any]:
    target = Path(path) if path is not None else LEDGER_PATH
    with _LEDGER_LOCK:
        normalized = {
            "actual_balance_usd": _clean_usd(data.get("actual_balance_usd"), allow_none=True),
            "calibrated_at": str(data.get("calibrated_at") or ""),
            "reserve_usd": _clean_usd(data.get("reserve_usd", 0.5), allow_none=False),
            "hard_stop_enabled": bool(data.get("hard_stop_enabled", True)),
            "note": str(data.get("note") or "")[:120],
            "updated_at": str(data.get("updated_at") or now_iso()),
        }
        if normalized["actual_balance_usd"] is None:
            normalized["calibrated_at"] = ""
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(normalized, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, target)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
        return normalized


def estimate_attempt_usd(
    input_tokens: int | None,
    cached_input_tokens: int | None,
    output_tokens: int | None,
    *,
    model: str = "",
) -> float | None:
    if input_tokens is None or output_tokens is None:
        return None
    if input_tokens < 0 or output_tokens < 0:
        return None
    pricing = pricing_for_model(model)
    cached = min(max(0, cached_input_tokens or 0), input_tokens)
    uncached = input_tokens - cached
    return (
        uncached * pricing["input_per_m"]
        + cached * pricing["cached_input_per_m"]
        + output_tokens * pricing["output_per_m"]
    ) / 1_000_000.0


def _empty_bucket() -> dict[str, Any]:
    return {
        "calls": 0,
        "input_tokens": 0,
        "cached_input_tokens": 0,
        "output_tokens": 0,
        "estimated_usd": 0.0,
        "unknown_usage_calls": 0,
        "last_call_at": "",
    }


def _parse_iso(value: str) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        return dt if dt.tzinfo else dt.replace(tzinfo=BEIJING)
    except ValueError:
        return None


def summarize_spend(*, since: str = "", db_path: Path | None = None) -> dict[str, Any]:
    from . import audit

    target_db = Path(db_path) if db_path is not None else getattr(audit, "DB_PATH", None)
    result = {
        "total": _empty_bucket(),
        "aistudio": _empty_bucket(),
        "vertex": _empty_bucket(),
    }
    if target_db is None or not target_db.is_file():
        return result

    since_dt = _parse_iso(since)
    db = None
    try:
        resolved = target_db.resolve()
        db = sqlite3.connect(f"file:{resolved.as_posix()}?mode=ro", uri=True, timeout=3)
        db.row_factory = sqlite3.Row
        sql = """SELECT station_id, model, status, http_status, started_at,
                      input_tokens, cached_input_tokens, output_tokens
               FROM attempts
               WHERE station_id IN (?, ?)"""
        params: list[Any] = [AISTUDIO_STATION_ID, VERTEX_STATION_ID]
        if since:
            sql += " AND started_at >= ?"
            params.append(since[:19])
        sql += " ORDER BY started_at ASC"
        rows = db.execute(sql, params).fetchall()
    except sqlite3.Error:
        return result
    finally:
        if db is not None:
            db.close()

    for row in rows:
        started_at = str(row["started_at"] or "")
        if since:
            row_dt = _parse_iso(started_at)
            if since_dt and row_dt:
                if row_dt < since_dt:
                    continue
            elif started_at < since:
                continue

        status = str(row["status"] or "")
        http_status = int(row["http_status"] or 0)
        inp = row["input_tokens"]
        cached = row["cached_input_tokens"]
        out = row["output_tokens"]
        billable = status in {"ok", "refusal", "empty_content"} or http_status == 200 or inp is not None or out is not None
        if not billable:
            continue

        channel_key = "aistudio" if row["station_id"] == AISTUDIO_STATION_ID else "vertex"
        cost = estimate_attempt_usd(inp, cached, out, model=str(row["model"] or ""))
        for bucket in (result[channel_key], result["total"]):
            bucket["calls"] += 1
            if started_at and (not bucket["last_call_at"] or started_at > bucket["last_call_at"]):
                bucket["last_call_at"] = started_at
            if cost is None:
                bucket["unknown_usage_calls"] += 1
            else:
                valid_cached = min(max(0, cached or 0), inp)
                bucket["input_tokens"] += inp
                bucket["cached_input_tokens"] += valid_cached
                bucket["output_tokens"] += out
                bucket["estimated_usd"] = round(bucket["estimated_usd"] + cost, 6)
    return result


def credit_snapshot(
    env: Mapping[str, str] | None = None,
    *,
    ledger_path: Path | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    environment = _env_map(env)
    ledger = load_ledger(ledger_path)
    since_calibration = summarize_spend(since=ledger["calibrated_at"], db_path=db_path)
    all_time = summarize_spend(since="", db_path=db_path) if ledger["calibrated_at"] else since_calibration

    actual = ledger["actual_balance_usd"]
    spent_since = since_calibration["total"]["estimated_usd"]
    estimated_remaining = round(actual - spent_since, 6) if actual is not None else None
    blocked = bool(
        ledger["hard_stop_enabled"]
        and estimated_remaining is not None
        and estimated_remaining <= ledger["reserve_usd"]
    )
    aistudio_ready = bool(str(environment.get(AISTUDIO_KEY_ENV) or "").strip())
    vertex_state = vertex_credential_state(environment)
    return {
        "actual_balance_usd": actual,
        "calibrated_at": ledger["calibrated_at"],
        "reserve_usd": ledger["reserve_usd"],
        "hard_stop_enabled": ledger["hard_stop_enabled"],
        "note": ledger["note"],
        "updated_at": ledger["updated_at"],
        "estimated_remaining_usd": estimated_remaining,
        "blocked": blocked,
        "block_reason": LIMIT_REASON if blocked else "",
        "block_message": LIMIT_MESSAGE if blocked else "",
        "since_calibration": since_calibration,
        "all_time": all_time,
        "channels": {
            "aistudio": {
                "station_id": AISTUDIO_STATION_ID,
                "label": "Google 官方 · AI Studio（赠金）",
                "configured": aistudio_ready,
                "missing_env": [] if aistudio_ready else [AISTUDIO_KEY_ENV],
            },
            "vertex": {
                "station_id": VERTEX_STATION_ID,
                "label": "Google 官方 · Vertex AI（赠金）",
                "configured": vertex_state["ready"],
                "missing_env": list(vertex_state["missing"]),
                "location": vertex_state["location"],
            },
        },
        "pricing": dict(CARBON_PRICING),
        "pricing_by_model": {
            "gemini-4-carbon": dict(CARBON_PRICING),
            "gemini-helium": dict(HELIUM_PRICING),
        },
        "refreshed_at": now_iso(),
        "actual_source_note": (
            "Google 未提供赠金/预充余额实时查询接口；实际余额以你在控制台核对后手动校准为准，"
            "当前预估余额会在每次 AI Studio 与 Vertex 官方调用后按实际 token 自动合并扣减。"
        ),
    }


_UNSET = object()


def update_ledger(
    *,
    actual_balance_usd: Any = _UNSET,
    reserve_usd: Any = _UNSET,
    hard_stop_enabled: Any = _UNSET,
    note: Any = _UNSET,
    recalibrate: bool = False,
    ledger_path: Path | None = None,
    db_path: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    with _LEDGER_LOCK:
        current = load_ledger(ledger_path)
        updated = dict(current)
        now = now_iso()
        if actual_balance_usd is not _UNSET:
            cleaned = _clean_usd(actual_balance_usd, allow_none=True)
            updated["actual_balance_usd"] = cleaned
            updated["calibrated_at"] = now if cleaned is not None else ""
        elif recalibrate and updated["actual_balance_usd"] is not None:
            updated["calibrated_at"] = now
        if reserve_usd is not _UNSET:
            updated["reserve_usd"] = _clean_usd(reserve_usd, allow_none=False)
        if hard_stop_enabled is not _UNSET:
            updated["hard_stop_enabled"] = bool(hard_stop_enabled)
        if note is not _UNSET:
            updated["note"] = str(note or "").strip()[:120]
        updated["updated_at"] = now
        save_ledger(updated, ledger_path)
    return credit_snapshot(env, ledger_path=ledger_path, db_path=db_path)


def station_id_for_url(url: str) -> str:
    host = urlsplit(str(url or "")).hostname or ""
    if host == "generativelanguage.googleapis.com":
        return AISTUDIO_STATION_ID
    if host == "aiplatform.googleapis.com" or host.endswith("-aiplatform.googleapis.com"):
        return VERTEX_STATION_ID
    return ""


def credit_blocked(
    station_id: str,
    *,
    api_url: str = "",
    ledger_path: Path | None = None,
    db_path: Path | None = None,
) -> bool:
    target_station = station_id if station_id in OFFICIAL_STATION_IDS else station_id_for_url(api_url)
    if target_station not in OFFICIAL_STATION_IDS:
        return False
    ledger = load_ledger(ledger_path)
    if not ledger["hard_stop_enabled"] or ledger["actual_balance_usd"] is None:
        return False
    spent = summarize_spend(since=ledger["calibrated_at"], db_path=db_path)["total"]["estimated_usd"]
    remaining = round(ledger["actual_balance_usd"] - spent, 6)
    return remaining <= ledger["reserve_usd"]


__all__ = [
    "AISTUDIO_BASE_URL",
    "AISTUDIO_KEY_ENV",
    "AISTUDIO_STATION_ID",
    "CARBON_PRICING",
    "GoogleCreditLimitReached",
    "HELIUM_PRICING",
    "LEDGER_PATH",
    "LIMIT_MESSAGE",
    "LIMIT_REASON",
    "OFFICIAL_STATION_IDS",
    "VERTEX_CREDENTIALS_ENV",
    "VERTEX_LOCATION_ENV",
    "VERTEX_PROJECT_ENV",
    "VERTEX_STATION_ID",
    "VertexBearerAuth",
    "build_service_account_jwt",
    "credit_blocked",
    "credit_snapshot",
    "estimate_attempt_usd",
    "load_ledger",
    "load_vertex_service_account",
    "pricing_for_model",
    "resolve_vertex_credentials_path",
    "save_ledger",
    "summarize_spend",
    "update_ledger",
    "vertex_credential_state",
    "vertex_location",
    "vertex_openai_base_url",
]
