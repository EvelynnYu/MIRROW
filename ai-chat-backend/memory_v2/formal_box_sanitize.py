"""Shared L1/L2 boundary helpers for formal-box JSON parsing."""
from __future__ import annotations

import json
from typing import Any, Sequence

from .encoding import EncodingContractError


def _extract_mapping(
    value: Any,
    *,
    error_code: str,
    path: str,
    subject: str,
    required: Sequence[str],
    optional: Sequence[str] = (),
    notes: list[str] | None = None,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise EncodingContractError(
            error_code,
            repair_details=(f'{subject}必须是 JSON 对象，实际类型：{type(value).__name__}',),
        )
    missing = [key for key in required if key not in value]
    if missing:
        raise EncodingContractError(
            error_code,
            repair_details=(f'{subject}缺少必需字段：{", ".join(missing)}',),
        )
    allowed = tuple(dict.fromkeys((*required, *optional)))
    extra = [str(key) for key in value if key not in allowed]
    if extra and notes is not None:
        notes.append(f'{path}:ignored_keys={",".join(extra)}')
    return {key: value[key] for key in allowed if key in value}


def decode_json_object(
    raw: Any,
    *,
    root_error: str,
    required: Sequence[str],
    optional: Sequence[str] = (),
    notes: list[str] | None = None,
) -> dict[str, Any]:
    """Decode a JSON object, verify required root keys, and drop unknown keys."""
    value = json.loads(raw) if isinstance(raw, str) else raw
    return _extract_mapping(
        value,
        error_code=root_error,
        path='root',
        subject='根对象',
        required=required,
        optional=optional,
        notes=notes,
    )


def extract_object(
    item: Any,
    *,
    error_code: str,
    path: str,
    required: Sequence[str],
    optional: Sequence[str] = (),
    notes: list[str] | None = None,
) -> dict[str, Any]:
    """Validate a nested JSON object's required keys and drop unknown keys."""
    return _extract_mapping(
        item,
        error_code=error_code,
        path=path,
        subject=f'{path} ',
        required=required,
        optional=optional,
        notes=notes,
    )


def optional_list(
    mapping: dict[str, Any],
    key: str,
    *,
    error_code: str,
    path: str,
    notes: list[str] | None = None,
) -> list[Any]:
    """Normalize omitted or null optional lists to []; reject other non-list values."""
    if key not in mapping:
        return []
    value = mapping[key]
    if value is None:
        if notes is not None:
            notes.append(f'{path}.{key}:null_to_list')
        return []
    if isinstance(value, list):
        return value
    raise EncodingContractError(
        error_code,
        repair_details=(f'{path}.{key} 必须是数组，实际类型：{type(value).__name__}',),
    )


def dedup_preserve_order(items: Sequence[str]) -> list[str]:
    """Deduplicate strings while preserving their original order."""
    return list(dict.fromkeys(items))
