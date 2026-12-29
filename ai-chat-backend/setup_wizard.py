"""Fresh-deployment detection, module readiness summary, and quick setup helpers."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from api_sources.config import ConfigError, RoutingConfig, Station, ModelSource
from api_sources.policies import CategoryPolicy, INTELLIGENCE_TIERS

STARTER_STATION_ID = "starter_main"
STARTER_MODEL_ID = "starter_main_chat"
STARTER_KEY_ENV = "MIRROW_RELAY_KEY_STARTER_MAIN"
STARTER_PROFILE_ID = f"custom:{STARTER_STATION_ID}:{STARTER_MODEL_ID}"

PRESET_DEFAULTS = {
    "deepseek": {
        "station_name": "DeepSeek 官方",
        "base_url": "https://api.deepseek.com/v1",
        "model_name": "deepseek-chat",
        "profile": "deepseek",
    },
    "openai_compat": {
        "station_name": "我的主模型站点",
        "base_url": "",
        "model_name": "",
        "profile": "generic",
    },
    "glm": {
        "station_name": "智谱 GLM",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model_name": "glm-4-plus",
        "profile": "glm",
    },
    "ollama": {
        "station_name": "本地 Ollama",
        "base_url": "http://127.0.0.1:11434/v1",
        "model_name": "qwen2.5:14b",
        "profile": "generic",
    },
}


def _non_empty_secret(value: Any) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    lower = text.lower()
    return not (lower.startswith("your_") and lower.endswith("_here"))


def has_custom_persona(settings: Mapping[str, Any]) -> bool:
    persona = settings.get("aiPersona")
    if not isinstance(persona, dict):
        return False
    name = str(persona.get("name") or "").strip()
    prompt = str(persona.get("systemPrompt") or "").strip()
    return bool((name and name not in {"AI助手", "AI"}) or prompt)


def is_fresh_deployment(settings: Mapping[str, Any], has_main_model: bool) -> bool:
    """Return True only when this looks like an unconfigured first-time installation."""
    if settings.get("onboarding_completed") is True:
        return False
    if has_main_model:
        return False
    if has_custom_persona(settings):
        return False
    return True


def _resolve_has_main_model_safe() -> bool:
    try:
        from api_sources.config import ENV_PATH, load_config
        from api_sources.persona_expression import _effective_env
        from main_model_profiles import get_main_model_profiles

        config, env, _ = load_config(ENV_PATH)
        profiles = get_main_model_profiles(_effective_env(config, env))
        return any(not p.retired and p.available for p in profiles.values())
    except Exception:
        try:
            from main_model_profiles import get_main_model_profiles

            return any(not p.retired and p.available for p in get_main_model_profiles().values())
        except Exception:
            return False


def default_autonomous_enabled(settings: Mapping[str, Any], has_main_model: bool | None = None) -> bool:
    """Keep autonomous loops enabled for existing setups, but off by default on fresh installs."""
    ready = _resolve_has_main_model_safe() if has_main_model is None else bool(has_main_model)
    return not is_fresh_deployment(settings, ready)


def apply_quick_station_to_routing(
    config: RoutingConfig,
    *,
    preset: str = "openai_compat",
    station_name: str = "",
    base_url: str = "",
    api_key: str = "",
    model_name: str = "",
    follow_main_background: bool = True,
) -> RoutingConfig:
    """Add/update starter main station and optionally point background tiers to follow main."""
    spec = PRESET_DEFAULTS.get(preset, PRESET_DEFAULTS["openai_compat"])
    resolved_name = (station_name or "").strip() or spec["station_name"]
    resolved_url = (base_url or "").strip() or spec["base_url"]
    resolved_model = (model_name or "").strip() or spec["model_name"]
    if not resolved_url:
        raise ConfigError("请填写接口地址")
    if not resolved_model:
        raise ConfigError("请填写模型名称")

    updated = config.model_copy(deep=True)
    new_model = ModelSource(
        id=STARTER_MODEL_ID,
        label=resolved_model,
        model=resolved_model,
        profile=spec["profile"],
        json_mode="prompt",
        thinking="default",
        system_role="system",
        sampling=True,
        enabled=True,
        roles=["main", "expression", "internal"],
    )
    starter_station = Station(
        id=STARTER_STATION_ID,
        name=resolved_name,
        base_url=resolved_url,
        protocol="openai-chat",
        key_env=STARTER_KEY_ENV,
        api_key=api_key.strip() or None,
        enabled=True,
        models=[new_model],
    )
    others = [station for station in updated.stations if station.id != STARTER_STATION_ID]
    updated.stations = [starter_station, *others]

    if follow_main_background:
        updated.policies = {
            tier: CategoryPolicy(inherit_from="main", peak_enabled=False)
            for tier in INTELLIGENCE_TIERS
        }
        updated.assignments = {}
        updated.overrides = {}
        for key, chain in updated.chains.items():
            updated.chains[key] = [STARTER_MODEL_ID, *[item for item in chain if item != STARTER_MODEL_ID]][:32]

    return updated


def build_module_readiness(
    settings: Mapping[str, Any],
    env: Mapping[str, str],
    *,
    has_main_model: bool,
    active_main_label: str,
    wander_enabled: bool,
    sentinel_enabled: bool,
    semantic_status: Mapping[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Return metadata-only module readiness cards (never exposes credentials or URLs)."""
    sem = dict(semantic_status) if semantic_status is not None else {}
    if not sem:
        try:
            from semantic_memory_setup import get_semantic_memory_status

            sem = get_semantic_memory_status()
        except Exception:
            sem = {}
    sem_state = str(sem.get("state") or ("ready" if sem.get("ready") else "needs_download"))
    sem_ready = bool(sem.get("ready"))
    sem_card_status = "ready" if sem_ready else ("needed" if sem_state in {"needs_download", "needs_enable", "error", "missing_packages"} else "optional")
    if sem_ready:
        dim = sem.get("dimension")
        sem_summary = f"已下载并启用本地向量召回（{sem.get('model_name', 'BAAI/bge-small-zh-v1.5')}" + (f"，{dim} 维" if dim else "") + "）"
    elif sem_state == "needs_enable":
        sem_summary = "模型权重已就绪，点击去启用即可开启本地语义检索"
    elif sem_state in {"downloading", "verifying"}:
        sem_summary = str(sem.get("progress_message") or "正在准备本地语义记忆…")
    elif sem_state == "missing_packages":
        sem_summary = "缺少 sentence-transformers 依赖，请先重新运行安装脚本"
    else:
        sem_summary = f"尚未下载 {sem.get('model_name', 'BAAI/bge-small-zh-v1.5')}（约 95 MB），点击即可一键下载校验并启用"

    vision_ready = any(
        _non_empty_secret(env.get(key))
        for key in ("DEEPSEEK_API_KEY", "DEEPSEEK_FLASH_API_KEY", "GLM_API_KEY", "SILICONFLOW_API_KEY", "CRAZYROUTER_API_KEY")
    ) or has_main_model
    tts_provider = str(env.get("MIRROW_TTS_PROVIDER") or "rvc").strip().lower()
    eleven_ready = _non_empty_secret(env.get("ELEVENLABS_API_KEY")) and bool(str(env.get("ELEVENLABS_VOICE_ID") or "").strip())
    voice_note = "已启用 ElevenLabs 克隆音色" if (tts_provider == "elevenlabs" and eleven_ready) else "默认 RVC / Edge TTS 开箱可用"
    weather_ready = bool(str(env.get("WEATHER_CITY") or "").strip() or _non_empty_secret(env.get("AMAP_API_KEY")))
    search_ready = str(env.get("SEARCH_PROVIDER") or "builtin").strip().lower() != "tavily" or _non_empty_secret(env.get("TAVILY_API_KEY"))
    games_ready = _non_empty_secret(env.get("CEDARTOY_MACHINE_TOKEN"))

    return [
        {
            "id": "chat_brain",
            "title": "主聊天大脑",
            "tier": "core",
            "status": "ready" if has_main_model else "needed",
            "summary": f"当前：{active_main_label}" if has_main_model else "尚未配置可用主模型",
            "target": "settings:api",
            "action_label": "切换/管理" if has_main_model else "去配置",
        },
        {
            "id": "semantic_memory",
            "title": "本地语义记忆",
            "tier": "core",
            "status": sem_card_status,
            "summary": sem_summary,
            "target": "wizard:semantic_memory",
            "action_label": "查看" if sem_ready else ("准备中" if sem_state in {"downloading", "verifying"} else "下载并启用"),
        },
        {
            "id": "wander",
            "title": "漫想模式",
            "tier": "core",
            "status": "ready" if wander_enabled else "off",
            "summary": "已开启 · 空闲时会自主翻书、听歌与分享" if wander_enabled else "当前关闭 · 新手可聊熟后随时在设置首页打开",
            "target": "settings:interaction",
            "action_label": "详细设置",
        },
        {
            "id": "sentinel",
            "title": "硅基感知（哨兵）",
            "tier": "core",
            "status": "ready" if sentinel_enabled else "off",
            "summary": "已开启 · 主动感知步数、作息与天气变化" if sentinel_enabled else "当前关闭 · 不触发额外后台感知分析",
            "target": "settings:interaction",
            "action_label": "详细设置",
        },
        {
            "id": "vision",
            "title": "视觉识图",
            "tier": "enhanced",
            "status": "ready" if vision_ready else "optional",
            "summary": "发图与看图已就绪" if vision_ready else "想发图或识屏时，可补充多模态模型密钥",
            "target": "settings:api",
            "action_label": "配置",
        },
        {
            "id": "voice",
            "title": "语音朗读",
            "tier": "enhanced",
            "status": "ready",
            "summary": voice_note,
            "target": "settings:general",
            "action_label": "设置",
        },
        {
            "id": "weather_search",
            "title": "天气与联网搜索",
            "tier": "enhanced",
            "status": "ready" if (weather_ready and search_ready) else "optional",
            "summary": "天气/搜索已部分就绪；可按需在 .env 补充城市或高德/Tavily Key" if not (weather_ready and search_ready) else "本地天气与搜索已就绪",
            "target": "settings:interaction",
            "action_label": "查看",
        },
        {
            "id": "miband",
            "title": "小米手环",
            "tier": "hardware",
            "status": "optional",
            "summary": "需在手机 APK 端蓝牙配对同步心率与睡眠，PC 端无需单独配 Key",
            "target": "modal:sentinel",
            "action_label": "查看面板",
        },
        {
            "id": "games",
            "title": "游戏厅（CedarToy）",
            "tier": "module",
            "status": "ready" if games_ready else "optional",
            "summary": "CedarToy 账号已接入" if games_ready else "需要让 AI 玩游戏并主动邀约时，可按说明接入机器账号",
            "target": "view:machineLife",
            "action_label": "查看",
        },
    ]
