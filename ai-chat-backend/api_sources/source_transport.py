"""One source attempt; official OpenAI/Google endpoints use the configured local proxy."""
import asyncio
import httpx
from .official_openai import configured_proxy
from urllib.parse import urlsplit


def billing_provider(station):
    if station.get('protocol') == 'google-vertex' or station.get('id') in {'google_aistudio_official', 'google_vertex_official'}:
        return 'google_official'
    if urlsplit(station.get('base_url', '')).hostname == 'api.openai.com':
        return 'openai'
    if station.get('id') == 'siliconflow':
        return 'siliconflow'
    if station.get('id') in {'deepseek_direct', 'deepseek_expression', 'deepseek_main'}:
        return 'deepseek'
    return 'unknown'


async def post(client, source, url, payload, headers, timeout):
    cap = source['model'].get('attempt_timeout_seconds')
    if cap:
        try:
            async with asyncio.timeout(cap):
                return await _post(client, source, url, payload, headers, timeout)
        except TimeoutError:
            raise httpx.ReadTimeout('source_attempt_timeout') from None
    return await _post(client, source, url, payload, headers, timeout)


async def _post(client, source, url, payload, headers, timeout):
    station = source['station']
    if station.get('protocol') == 'google-vertex':
        from .google_official import access_token
        headers = {**headers, 'Authorization': 'Bearer ' + await asyncio.to_thread(access_token)}
    proxy = configured_proxy(url)
    if proxy:
        async with httpx.AsyncClient(timeout=timeout, proxy=proxy, trust_env=False, follow_redirects=False) as proxied:
            return await proxied.post(url, json=payload, headers=headers)
    return await client.post(url, json=payload, headers=headers, timeout=timeout)
