"""Select the configured AI main source for standalone, tool-free requests."""
import asyncio


async def main_source(*, vision=False, profile_id=None):
    from main_model_profiles import get_configured_profile_id, get_main_model_profile
    from api_sources.config import load_config, ModelSource
    from .main_route import manual_attempt_timeout
    from behavior_scheduler import get_global_scheduler
    scheduler = await get_global_scheduler()
    config, env, _ = await asyncio.to_thread(load_config)
    selected = profile_id or getattr(scheduler, 'main_model_profile_id', None) or get_configured_profile_id(env)
    profile = get_main_model_profile(selected, env)
    if vision and not profile.supports_vision:
        selected = 'deepseek-flash'
        profile = get_main_model_profile(selected, env)
        if not profile.supports_vision:
            raise ValueError('visual_source_unavailable')
    selection = {'selection': selected, 'manual': True,
                 'timeout_seconds': manual_attempt_timeout(profile) or config.timeout_seconds}
    if not profile.api_key:
        raise ValueError('当前底模尚未配置')
    for station in config.stations:
        for model in station.models:
            if (station.base_url.rstrip('/') == profile.base_url.rstrip('/') and model.model == profile.model
                    and station.enabled and model.enabled and env.get(station.key_env)
                    and env[station.key_env] == profile.api_key
                    and (not profile.station_id or profile.station_id == station.id)):
                return {'station': station.model_dump(), 'model': model.model_dump(), 'api_key': env[station.key_env], 'ordinal': 1}, selection
    source = dict(station=dict(id=profile.station_id or 'main_' + profile.id, name=profile.station_name or profile.label,
                              base_url=profile.base_url, protocol='openai-chat', enabled=True),
                  model=ModelSource(id=profile.id.replace('.', '_'), label=profile.label, model=profile.model,
                                    profile='gemini' if 'gemini' in profile.id else 'generic').model_dump(),
                  api_key=profile.api_key, ordinal=1)
    return source, selection
