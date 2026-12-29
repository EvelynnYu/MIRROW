"""First-run status, download, verification, and activation for local semantic memory."""
from __future__ import annotations

import importlib.util
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from dotenv import dotenv_values

from memory_v2.semantic_profile import DEFAULT_MODEL_NAME, discover_local_semantic_profile

logger = logging.getLogger(__name__)

_BACKEND_ROOT = Path(__file__).resolve().parent
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_MIRROR_ENDPOINTS: dict[str, tuple[str, ...]] = {
    "auto": ("https://hf-mirror.com", "https://huggingface.co"),
    "hf-mirror": ("https://hf-mirror.com",),
    "official": ("https://huggingface.co",),
}
_ESSENTIAL_IGNORE_PATTERNS = (
    "*.bin",
    "onnx/*",
    "*.onnx",
    "openvino/*",
    "*.xml",
    "flax_model.msgpack",
    "tf_model.h5",
    "*.ot",
    "*.h5",
)
_LEGACY_BIN_IGNORE_PATTERNS = (
    "onnx/*",
    "*.onnx",
    "openvino/*",
    "*.xml",
    "flax_model.msgpack",
    "tf_model.h5",
    "*.ot",
    "*.h5",
)
_RECEIPT_FILENAME = ".semantic_memory_verified.json"

_WORKER_LOCK = threading.Lock()
_WORKER_STATE: dict[str, Any] = {
    "phase": "idle",  # idle | downloading | verifying | error
    "progress_message": "",
    "last_error": "",
    "mirror": "auto",
    "endpoint_used": "",
    "dimension": None,
    "verified_model": "",
    "verified_revision": "",
}


def _packages_state() -> tuple[bool, bool]:
    has_core = all(
        importlib.util.find_spec(pkg) is not None
        for pkg in ("sentence_transformers", "numpy", "sklearn", "huggingface_hub")
    )
    has_faiss = importlib.util.find_spec("faiss") is not None
    return has_core, has_faiss


def _effective_env(backend_root: Path, env_path: Path | None) -> tuple[Path, dict[str, str]]:
    target_env = Path(env_path) if env_path is not None else (backend_root / ".env")
    disk_values = (
        {k: v for k, v in dotenv_values(target_env).items() if v is not None}
        if target_env.is_file()
        else {}
    )
    merged = {**os.environ, **disk_values}
    return target_env, merged


def _safe_snapshot_label(snapshot_path: Path, backend_root: Path) -> str:
    try:
        return snapshot_path.resolve().relative_to(backend_root.resolve()).as_posix()
    except ValueError:
        return f"{snapshot_path.parent.parent.name}/snapshots/{snapshot_path.name}"


def _resolve_cache_root(backend_root: Path, env: Mapping[str, str] | None = None) -> Path:
    raw = str((env or {}).get("MIRROW_MEMORY_V2_MODEL_CACHE") or "").strip()
    return Path(raw).resolve() if raw else (backend_root / "model_cache").resolve()


def _receipt_path(backend_root: Path, env: Mapping[str, str] | None = None) -> Path:
    return _resolve_cache_root(backend_root, env) / _RECEIPT_FILENAME


def _read_verification_receipt(backend_root: Path, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    path = _receipt_path(backend_root, env)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_verification_receipt(
    backend_root: Path,
    env: Mapping[str, str] | None,
    *,
    model_name: str,
    revision: str,
    dimension: int | None,
) -> Path:
    path = _receipt_path(backend_root, env)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "model_name": model_name,
        "revision": revision,
        "dimension": dimension,
        "verified_at": datetime.now(timezone.utc).isoformat(),
    }
    fd, temp_name = tempfile.mkstemp(prefix=".sem-receipt-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    return path


def _live_context_shadow_state() -> tuple[str, str]:
    """Return (warmup_status, semantic_setup_status) without launching side-effect warmups."""
    try:
        from memory_v2 import context_shadow

        if not context_shadow._enabled():
            return "disabled", ""
        configured = context_shadow._configured_paths()
        if configured is None:
            return "not_configured", ""
        with context_shadow._service_lock:
            state = context_shadow._service_states.get(configured)
            if state is None:
                return "", ""
            if state.status == "error":
                return "error", f"setup_error:{state.error_type or 'WarmupError'}"
            if state.status == "ready" and state.service is not None:
                return "ready", str(getattr(state.service, "semantic_setup_status", "") or "")
            return str(state.status or ""), ""
    except Exception:
        return "", ""


def _configured_db_exists(raw_dbs: str) -> bool:
    for item in raw_dbs.split(os.pathsep):
        cleaned = item.strip()
        if cleaned and Path(cleaned).is_file():
            return True
    return False


def get_semantic_memory_status(
    backend_root: Path | None = None,
    env_path: Path | None = None,
) -> dict[str, Any]:
    """Return metadata-only local semantic memory readiness without leaking host paths."""
    root = Path(backend_root or _BACKEND_ROOT).resolve()
    _, env = _effective_env(root, env_path)
    packages_installed, faiss_available = _packages_state()
    model_name = str(env.get("MIRROW_MEMORY_V2_SEMANTIC_MODEL") or DEFAULT_MODEL_NAME).strip() or DEFAULT_MODEL_NAME

    model_downloaded = False
    snapshot_label = ""
    snapshot_revision = ""
    try:
        profile = discover_local_semantic_profile(root, environ=env)
        model_name = profile.model_name
        snapshot_revision = profile.revision
        model_downloaded = True
        snapshot_label = _safe_snapshot_label(profile.snapshot_path, root)
    except Exception:
        model_downloaded = False

    context_mode = str(env.get("MIRROW_MEMORY_V2_CONTEXT_MODE") or "").strip().casefold()
    legacy_shadow = str(env.get("MIRROW_MEMORY_V2_CONTEXT_SHADOW") or "").strip().casefold() in _TRUE_VALUES
    effective_mode = (
        context_mode
        if context_mode in {"disabled", "shadow", "enabled"}
        else ("shadow" if legacy_shadow else "disabled")
    )
    raw_dbs = str(env.get("MIRROW_MEMORY_V2_DBS") or env.get("MIRROW_MEMORY_V2_SHADOW_DBS") or "").strip()
    db_ready = bool(raw_dbs) and _configured_db_exists(raw_dbs)
    memory_v2_enabled = effective_mode == "enabled" and db_ready
    semantic_recall_enabled = (
        str(
            env.get("MIRROW_MEMORY_V2_SEMANTIC_ENABLED")
            or env.get("MIRROW_MEMORY_V2_SEMANTIC_SHADOW")
            or ""
        )
        .strip()
        .casefold()
        in _TRUE_VALUES
    )

    live_warmup_status, live_sem_status = _live_context_shadow_state()
    live_error = live_warmup_status == "error" or live_sem_status.startswith("setup_error:")

    receipt = _read_verification_receipt(root, env) if model_downloaded else {}
    receipt_matches = bool(
        model_downloaded
        and receipt.get("model_name") == model_name
        and receipt.get("revision") == snapshot_revision
    )

    with _WORKER_LOCK:
        phase = str(_WORKER_STATE["phase"])
        progress_message = str(_WORKER_STATE["progress_message"])
        last_error = str(_WORKER_STATE["last_error"])
        mirror = str(_WORKER_STATE["mirror"])
        dimension = _WORKER_STATE["dimension"]
        worker_matches = bool(
            model_downloaded
            and _WORKER_STATE["verified_model"] == model_name
            and _WORKER_STATE["verified_revision"] == snapshot_revision
        )

    if dimension is None and receipt_matches:
        dimension = receipt.get("dimension")

    verified = bool(worker_matches or receipt_matches or live_sem_status == "configured")
    ready = bool(
        packages_installed
        and model_downloaded
        and memory_v2_enabled
        and semantic_recall_enabled
        and verified
        and not live_error
    )

    if phase in {"downloading", "verifying"}:
        state = phase
    elif not packages_installed:
        state = "missing_packages"
    elif (phase == "error" and last_error and not ready) or (live_error and memory_v2_enabled and semantic_recall_enabled):
        state = "error"
        if not last_error and live_sem_status:
            last_error = f"语义索引预热异常: {live_sem_status}"
    elif not model_downloaded:
        state = "needs_download"
    elif not (memory_v2_enabled and semantic_recall_enabled and verified):
        state = "needs_enable"
    else:
        state = "ready"

    return {
        "packages_installed": packages_installed,
        "faiss_available": faiss_available,
        "model_name": model_name,
        "model_downloaded": model_downloaded,
        "snapshot_path": snapshot_label,
        "memory_v2_enabled": memory_v2_enabled,
        "semantic_recall_enabled": semantic_recall_enabled,
        "verified": verified,
        "ready": ready,
        "state": state,
        "progress_message": progress_message,
        "last_error": last_error,
        "mirror": mirror,
        "dimension": dimension,
    }


def _atomic_update_env(env_path: Path, updates: Mapping[str, str]) -> None:
    from main_model_profiles import _ENV_LOCK

    with _ENV_LOCK:
        original = env_path.read_text(encoding="utf-8") if env_path.is_file() else ""
        newline = "\r\n" if "\r\n" in original else "\n"
        rendered: list[str] = []
        remaining = dict(updates)
        for line in original.splitlines():
            match = re.match(r"^\s*(?:export\s+)?([A-Z][A-Z0-9_]*)\s*=", line)
            if match and match.group(1) in updates:
                key = match.group(1)
                if key in remaining:
                    rendered.append(f"{key}={remaining.pop(key)}")
            else:
                rendered.append(line)
        for key, value in remaining.items():
            rendered.append(f"{key}={value}")
        body = newline.join(rendered) + newline

        env_path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=f".{env_path.name}.", suffix=".tmp", dir=env_path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                handle.write(body)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, env_path)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
        os.environ.update(updates)


def persist_semantic_memory_env(
    backend_root: Path | None = None,
    env_path: Path | None = None,
) -> dict[str, str]:
    """Ensure memory_v2.db is initialised and write semantic-recall config atomically to .env."""
    from memory_v2.store import MemoryV2Store

    root = Path(backend_root or _BACKEND_ROOT).resolve()
    target_env, env = _effective_env(root, env_path)
    default_db = (root / "events" / "memory_v2" / "memory_v2.db").resolve()
    default_fts = (root / "events" / "memory_v2" / "memory_v2_recall_fts.db").resolve()

    existing_dbs = str(env.get("MIRROW_MEMORY_V2_DBS") or env.get("MIRROW_MEMORY_V2_SHADOW_DBS") or "").strip()
    existing_fts = str(env.get("MIRROW_MEMORY_V2_RECALL_CACHE") or "").strip()
    if not existing_dbs:
        default_db.parent.mkdir(parents=True, exist_ok=True)
        if not default_db.is_file():
            MemoryV2Store(default_db, initialise=True)
    else:
        for item in existing_dbs.split(os.pathsep):
            cleaned = item.strip()
            if cleaned and not Path(cleaned).is_file():
                Path(cleaned).parent.mkdir(parents=True, exist_ok=True)
                MemoryV2Store(cleaned, initialise=True)
                break
    default_fts.parent.mkdir(parents=True, exist_ok=True)

    updates = {
        "MIRROW_MEMORY_V2_CONTEXT_MODE": "enabled",
        "MIRROW_MEMORY_V2_DBS": existing_dbs or default_db.as_posix(),
        "MIRROW_MEMORY_V2_RECALL_CACHE": existing_fts or default_fts.as_posix(),
        "MIRROW_MEMORY_V2_SEMANTIC_ENABLED": "1",
        "MIRROW_MEMORY_V2_SEMANTIC_BACKGROUND_REBUILD": "1",
    }
    _atomic_update_env(target_env, updates)
    return updates


def _reuse_existing_global_snapshot(
    root: Path,
    model_name: str,
    cache_root: Path,
    env: Mapping[str, str],
) -> Path | None:
    """Reuse an already downloaded snapshot from ~/.cache/huggingface/hub without network."""
    global_hub = Path(os.path.expanduser("~")) / ".cache" / "huggingface" / "hub"
    if not global_hub.is_dir() or global_hub.resolve() == cache_root.resolve():
        return None
    try:
        global_env = {**env, "MIRROW_MEMORY_V2_MODEL_CACHE": str(global_hub)}
        profile = discover_local_semantic_profile(root, environ=global_env)
    except Exception:
        return None
    if profile.model_name != model_name:
        return None

    target_snap = (
        cache_root
        / profile.snapshot_path.parent.parent.name
        / "snapshots"
        / profile.revision
    )
    if target_snap.is_dir() and (target_snap / "config.json").is_file() and (
        (target_snap / "model.safetensors").is_file() or (target_snap / "pytorch_model.bin").is_file()
    ):
        return target_snap

    target_snap.mkdir(parents=True, exist_ok=True)
    has_safetensors = (profile.snapshot_path / "model.safetensors").is_file()
    for src_item in profile.snapshot_path.rglob("*"):
        if not src_item.is_file():
            continue
        rel = src_item.relative_to(profile.snapshot_path)
        rel_posix = rel.as_posix()
        if rel_posix.startswith(("onnx/", "openvino/")) or rel.suffix in {".onnx", ".xml", ".ot", ".h5"}:
            continue
        if rel.name in {"flax_model.msgpack", "tf_model.h5"}:
            continue
        if has_safetensors and rel.suffix == ".bin":
            continue
        dst = target_snap / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists():
            shutil.copy2(src_item, dst)
    return target_snap


def format_download_error_message(raw_text: str) -> str:
    """Turn raw huggingface_hub/httpx errors into clear actionable Chinese hints."""
    lowered = str(raw_text or "").casefold()
    if (
        "socksio" in lowered
        or "missing dependencies for socks support" in lowered
        or ("socks" in lowered and ("pip install" in lowered or "importerror" in lowered or "modulenotfounderror" in lowered))
    ):
        return '检测到 SOCKS 代理但缺少 socksio 依赖，请执行 pip install "httpx[socks]" 后重试'
    lines = [line.strip() for line in str(raw_text or "").splitlines() if line.strip()]
    return lines[-1][:240] if lines else "下载失败"


def download_semantic_model_snapshot(
    model_name: str,
    cache_root: Path,
    mirror: str = "auto",
    timeout: int = 600,
) -> tuple[str, Path]:
    """Download essential HuggingFace snapshot files (~95 MB) in an isolated subprocess."""
    endpoints = _MIRROR_ENDPOINTS.get(mirror, _MIRROR_ENDPOINTS["auto"])
    cache_root.mkdir(parents=True, exist_ok=True)
    script = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "from huggingface_hub import snapshot_download\n"
        "repo_id, cache_dir, ignore_json, allow_bin = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4] == '1'\n"
        "path = Path(snapshot_download(repo_id=repo_id, cache_dir=cache_dir, local_files_only=False, ignore_patterns=json.loads(ignore_json)))\n"
        "if not allow_bin and not (path / 'model.safetensors').is_file() and not (path / 'pytorch_model.bin').is_file():\n"
        "    path = Path(snapshot_download(repo_id=repo_id, cache_dir=cache_dir, local_files_only=False, ignore_patterns=json.loads(sys.argv[5])))\n"
        "print(path)\n"
    )
    errors: list[str] = []
    for endpoint in endpoints:
        sub_env = {
            **os.environ,
            "PYTHONDONTWRITEBYTECODE": "1",
            "HF_HUB_OFFLINE": "0",
            "TRANSFORMERS_OFFLINE": "0",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "HF_ENDPOINT": endpoint,
        }
        try:
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-c",
                    script,
                    model_name,
                    str(cache_root),
                    json.dumps(list(_ESSENTIAL_IGNORE_PATTERNS)),
                    "0",
                    json.dumps(list(_LEGACY_BIN_IGNORE_PATTERNS)),
                ],
                capture_output=True,
                text=True,
                timeout=timeout,
                env=sub_env,
            )
        except subprocess.TimeoutExpired:
            errors.append(f"{endpoint}: 下载超时")
            continue
        if proc.returncode == 0:
            lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
            snap = Path(lines[-1]) if lines else cache_root
            return endpoint, snap
        raw_err = f"{proc.stderr or ''}\n{proc.stdout or ''}".strip() or f"exit {proc.returncode}"
        detail = format_download_error_message(raw_err)
        errors.append(f"{endpoint}: {detail}")
    raise RuntimeError("模型下载失败（" + "；".join(errors) + "）")


def verify_semantic_model_snapshot(
    backend_root: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Load downloaded snapshot strictly offline and verify finite embedding output."""
    import numpy as np
    from vector_embedder import VectorEmbedder

    root = Path(backend_root or _BACKEND_ROOT).resolve()
    profile = discover_local_semantic_profile(root, environ=environ)
    embedder = VectorEmbedder(
        model_name=str(profile.snapshot_path),
        cache_dir=str(_resolve_cache_root(root, environ)),
        local_only=True,
    )
    vec = embedder.embed_text("语义记忆校验")
    if vec is None or len(vec) <= 0 or not bool(np.isfinite(vec).all()):
        raise RuntimeError("向量模型输出无效，请重试下载校验")
    return {
        "model_name": profile.model_name,
        "revision": profile.revision,
        "dimension": int(len(vec)),
    }


def reset_worker_state_for_tests() -> None:
    """Reset in-memory worker status (intended only for unit tests)."""
    with _WORKER_LOCK:
        _WORKER_STATE.update({
            "phase": "idle",
            "progress_message": "",
            "last_error": "",
            "mirror": "auto",
            "endpoint_used": "",
            "dimension": None,
            "verified_model": "",
            "verified_revision": "",
        })


def activate_semantic_memory_runtime(
    backend_root: Path | None = None,
    env_path: Path | None = None,
) -> dict[str, Any]:
    """Persist runtime config, clear stale model caches, and warm context_shadow / scheduler."""
    import asyncio
    from memory_v2 import context_shadow, semantic_profile
    import shared_state
    import vector_embedder

    root = Path(backend_root or _BACKEND_ROOT).resolve()
    updates = persist_semantic_memory_env(root, env_path)
    try:
        semantic_profile.local_model.cache_clear()
    except Exception:
        pass
    vector_embedder.reset_global_embedder()

    warmup: dict[str, Any] = {}
    try:
        warmup = context_shadow.warm_context_shadow_from_environment(force=True)
        context_shadow.wait_for_recall_warmup(timeout=5.0)
        live_warmup, live_sem = _live_context_shadow_state()
        if live_warmup == "error" or live_sem.startswith("setup_error:"):
            raise RuntimeError(f"语义索引预热失败: {live_sem or live_warmup}")
    except RuntimeError:
        raise
    except Exception as exc:
        logger.warning("语义记忆后台预热失败: %s", exc)
        raise RuntimeError(f"语义索引预热失败: {exc}") from exc

    try:
        if shared_state.get_context_scheduler() is None:
            from context_scheduler_mcp import context_scheduler as cs_mod

            async def _init_cs():
                sched = await cs_mod.get_global_scheduler()
                if sched is not None and not getattr(sched, "initialized", False):
                    await sched.initialize()
                return sched

            try:
                asyncio.get_running_loop()
            except RuntimeError:
                sched = asyncio.run(_init_cs())
                if sched is not None and getattr(sched, "initialized", False):
                    shared_state.set_context_scheduler(sched)
    except Exception as exc:
        logger.warning("上下文调度器热激活失败: %s", exc)
    return {"updates": updates, "warmup": warmup}


def _run_setup_worker(
    *,
    root: Path,
    target_env: Path,
    mirror: str,
    downloader: Callable[[str, Path, str], tuple[str, Path]],
    verifier: Callable[[Path, Mapping[str, str] | None], dict[str, Any]],
    activator: Callable[[Path, Path], dict[str, Any]],
) -> None:
    try:
        _, env = _effective_env(root, target_env)
        model_name = str(env.get("MIRROW_MEMORY_V2_SEMANTIC_MODEL") or DEFAULT_MODEL_NAME).strip() or DEFAULT_MODEL_NAME
        cache_root = _resolve_cache_root(root, env)
        need_download = False
        try:
            discover_local_semantic_profile(root, environ=env)
        except Exception:
            reused = _reuse_existing_global_snapshot(root, model_name, cache_root, env)
            if reused is not None:
                try:
                    discover_local_semantic_profile(root, environ=env)
                except Exception:
                    need_download = True
            else:
                need_download = True

        endpoint_used = ""
        if need_download:
            with _WORKER_LOCK:
                _WORKER_STATE["phase"] = "downloading"
                _WORKER_STATE["progress_message"] = f"正在下载本地语义模型 {model_name}（约 95 MB）…"
                _WORKER_STATE["last_error"] = ""
            endpoint_used, _ = downloader(model_name, cache_root, mirror)

        with _WORKER_LOCK:
            _WORKER_STATE["phase"] = "verifying"
            _WORKER_STATE["progress_message"] = "正在校验本地向量计算并启用语义检索…"
            _WORKER_STATE["endpoint_used"] = endpoint_used

        verified = verifier(root, env)
        act_result = activator(root, target_env)
        _, updated_env = _effective_env(root, target_env)
        if not _configured_db_exists(str(updated_env.get("MIRROW_MEMORY_V2_DBS") or "")):
            raise RuntimeError("Memory V2 数据库未就绪，未能完成启用")
        warmup = (act_result or {}).get("warmup") if isinstance(act_result, dict) else None
        if isinstance(warmup, dict):
            w_status = str(warmup.get("status") or "")
            w_sem = str(warmup.get("semantic_status") or "")
            if w_status in {"error", "disabled", "not_configured"} or w_sem.startswith("setup_error:"):
                raise RuntimeError(f"语义索引状态异常: {w_sem or w_status}")

        _write_verification_receipt(
            root,
            updated_env,
            model_name=str(verified["model_name"]),
            revision=str(verified["revision"]),
            dimension=verified.get("dimension"),
        )

        with _WORKER_LOCK:
            _WORKER_STATE["phase"] = "idle"
            _WORKER_STATE["progress_message"] = f"已校验通过（向量维度 {verified['dimension']}）并启用本地语义记忆"
            _WORKER_STATE["last_error"] = ""
            _WORKER_STATE["dimension"] = verified.get("dimension")
            _WORKER_STATE["verified_model"] = str(verified["model_name"])
            _WORKER_STATE["verified_revision"] = str(verified["revision"])
    except Exception as exc:
        logger.warning("本地语义记忆初始化失败: %s", exc)
        with _WORKER_LOCK:
            _WORKER_STATE["phase"] = "error"
            _WORKER_STATE["progress_message"] = ""
            _WORKER_STATE["last_error"] = str(exc) or type(exc).__name__


def start_semantic_memory_setup(
    mirror: str = "auto",
    *,
    backend_root: Path | None = None,
    env_path: Path | None = None,
    blocking: bool = False,
    downloader: Callable[[str, Path, str], tuple[str, Path]] | None = None,
    verifier: Callable[[Path, Mapping[str, str] | None], dict[str, Any]] | None = None,
    activator: Callable[[Path, Path], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Trigger background download + offline verification + live activation idempotently."""
    root = Path(backend_root or _BACKEND_ROOT).resolve()
    target_env, _ = _effective_env(root, env_path)
    chosen_mirror = mirror if mirror in _MIRROR_ENDPOINTS else "auto"

    current = get_semantic_memory_status(root, target_env)
    if current["state"] in {"downloading", "verifying"}:
        return current
    if current["state"] == "ready":
        return current
    if not current["packages_installed"]:
        with _WORKER_LOCK:
            _WORKER_STATE["phase"] = "error"
            _WORKER_STATE["progress_message"] = ""
            _WORKER_STATE["last_error"] = "缺少 sentence-transformers / huggingface_hub 依赖，请先重新运行安装脚本。"
        return get_semantic_memory_status(root, target_env)

    with _WORKER_LOCK:
        _WORKER_STATE["phase"] = "verifying" if current["model_downloaded"] else "downloading"
        _WORKER_STATE["mirror"] = chosen_mirror
        _WORKER_STATE["last_error"] = ""
        _WORKER_STATE["progress_message"] = (
            "正在校验本地模型并启用语义检索…"
            if current["model_downloaded"]
            else f"准备下载本地语义模型 {current['model_name']}（约 95 MB）…"
        )

    args = {
        "root": root,
        "target_env": target_env,
        "mirror": chosen_mirror,
        "downloader": downloader or download_semantic_model_snapshot,
        "verifier": verifier or verify_semantic_model_snapshot,
        "activator": activator or activate_semantic_memory_runtime,
    }
    if blocking:
        _run_setup_worker(**args)
    else:
        thread = threading.Thread(
            target=_run_setup_worker,
            kwargs=args,
            name="semantic-memory-setup",
            daemon=True,
        )
        thread.start()
    return get_semantic_memory_status(root, target_env)
