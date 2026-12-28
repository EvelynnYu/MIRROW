"""Bounded, DNS-pinned HTTP client for another family's public social API."""

from __future__ import annotations

import asyncio
import hashlib
import json
import ssl
import time
from urllib.parse import urlsplit

import certifi
import httpx

from public_network_guard import pin_request, public_destination
from .remote_sites import RemoteSite, RemoteSiteError

# Windows 的系统证书存储枚举在部分环境下会长时间阻塞（曾把主事件循环堵住
# 二十分钟，导致 8005 迟迟不监听）。改用 certifi 固定的 CA bundle，并把
# 首次构建放到线程池，之后全进程共享同一个 SSLContext。
_shared_ssl: ssl.SSLContext | None = None
_ssl_lock: asyncio.Lock | None = None
_ME_CACHE_TTL_SECONDS = 60.0
_ME_CACHE: dict[tuple[str, str, str, str], tuple[float, dict]] = {}


def invalidate_remote_me_cache(site_id: str | None = None) -> None:
    if site_id is None:
        _ME_CACHE.clear()
        return
    for cache_key in [k for k in _ME_CACHE if k[0] == site_id]:
        _ME_CACHE.pop(cache_key, None)


def _ssl_lock_ref() -> asyncio.Lock:
    global _ssl_lock
    if _ssl_lock is None:
        _ssl_lock = asyncio.Lock()
    return _ssl_lock


def _build_ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certifi.where())


async def shared_ssl_context() -> ssl.SSLContext:
    """进程内共享的 SSLContext；构建走线程池，不阻塞事件循环。"""
    global _shared_ssl
    if _shared_ssl is not None:
        return _shared_ssl
    async with _ssl_lock_ref():
        if _shared_ssl is None:
            _shared_ssl = await asyncio.to_thread(_build_ssl_context)
    return _shared_ssl


class RemoteSocialClient:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self.transport = transport

    async def _transport(self) -> httpx.AsyncBaseTransport:
        """调用方传了 transport 就用它，否则基于共享 SSLContext 新建一个。

        httpx 在 client 关闭时会 aclose 传入的 transport，所以这里不做实例级
        共享，只共享开销最大的 SSLContext。
        """
        if self.transport is not None:
            return self.transport
        return httpx.AsyncHTTPTransport(verify=await shared_ssl_context())

    async def media(self, site: RemoteSite, actor: str, identifier: str, *, avatar: bool=False, profile_avatar: bool=False) -> tuple[bytes,str]:
        import re
        if not re.fullmatch(r'[0-9a-f]{64}\.(png|gif|mp3)',identifier) or actor not in {'human','ai'}:
            raise RemoteSiteError('invalid_social_request')
        if ((avatar or profile_avatar) and not identifier.endswith('.png')) or (profile_avatar and not avatar):
            raise RemoteSiteError('invalid_social_request')
        key = site.human_key if actor=='human' else site.ai_key
        if not site.enabled or not key:
            raise RemoteSiteError('social_site_identity_unavailable')
        path='/social/v1/profile-links/avatars/' if profile_avatar else '/social/v1/avatars/' if avatar else '/social/v1/decor/media/'
        url = site.origin+path+identifier
        address = await public_destination(url)
        async def pin(request):
            pin_request(request,urlsplit(site.origin),address)
        async with httpx.AsyncClient(timeout=20,transport=await self._transport(),follow_redirects=False,trust_env=False,event_hooks={'request':[pin]}) as client:
            async with client.stream('GET',url,headers={'Authorization':f'Bearer {key}'}) as response:
                if response.status_code!=200:
                    raise RemoteSiteError('social_media_unavailable')
                raw = bytearray()
                async for chunk in response.aiter_bytes():
                    raw.extend(chunk)
                    if len(raw)>10*1024*1024:
                        raise RemoteSiteError('social_response_too_large')
                mime = {'png':'image/png','gif':'image/gif','mp3':'audio/mpeg'}[identifier.rsplit('.',1)[1]]
                return bytes(raw),mime

    async def upload_media(self, site: RemoteSite, subject: str, raw: bytes):
        import re
        if not re.fullmatch(r'visitor:[A-Za-z0-9_-]{1,100}',subject) or len(raw)>10*1024*1024 or not site.enabled or not site.human_key:
            raise RemoteSiteError('invalid_social_request')
        url=site.origin+'/social/v1/decor/media/'+subject
        address=await public_destination(url)
        async def pin(request):
            pin_request(request,urlsplit(site.origin),address)
        async with httpx.AsyncClient(timeout=30,transport=await self._transport(),follow_redirects=False,trust_env=False,event_hooks={'request':[pin]}) as client:
            async with client.stream('POST',url,content=raw,headers={'Authorization':f'Bearer {site.human_key}','Content-Type':'application/octet-stream'}) as response:
                body=bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body)>4096:
                        raise RemoteSiteError('social_response_too_large')
                if response.status_code!=200:
                    raise RemoteSiteError('social_media_rejected')
        result=json.loads(body)
        if not isinstance(result,dict):
            raise RemoteSiteError('social_response_invalid')
        return result

    async def request(self, site: RemoteSite, actor: str, method: str, path: str,
                      *, payload: dict | None = None, params: dict | None = None) -> dict:
        if actor not in {'human', 'ai'} or method not in {'GET', 'POST', 'PUT', 'PATCH', 'DELETE'}:
            raise RemoteSiteError('invalid_social_request')
        if (not path.startswith('/social/v1/') or '//' in path or '..' in path
                or '?' in path or '#' in path or len(path) > 280):
            raise RemoteSiteError('invalid_social_request')
        key = site.human_key if actor == 'human' else site.ai_key
        if not key or not site.enabled:
            raise RemoteSiteError('social_site_identity_unavailable')
        me_cache_key = None
        if self.transport is None and method == 'GET' and path == '/social/v1/me' and params == {'arrival': 'false'}:
            key_hash = hashlib.sha256(key.encode('utf-8')).hexdigest()
            me_cache_key = (site.id, site.origin, actor, key_hash)
            cached_me = _ME_CACHE.get(me_cache_key)
            if cached_me is not None and (time.monotonic() - cached_me[0]) < _ME_CACHE_TTL_SECONDS:
                return dict(cached_me[1])
        url = site.origin + path
        expected = urlsplit(site.origin)
        try:
            address = await public_destination(url)
        except ValueError:
            raise RemoteSiteError('social_origin_not_public') from None

        async def pin(request: httpx.Request) -> None:
            pin_request(request, expected, address)

        try:
            async with httpx.AsyncClient(timeout=15, transport=await self._transport(),
                    follow_redirects=False, trust_env=False,
                    event_hooks={'request': [pin]}) as client:
                async with client.stream(method, url, json=payload, params=params,
                        headers={'Authorization': f'Bearer {key}', 'Accept': 'application/json'}) as response:
                    if response.status_code in {401, 403}:
                        if me_cache_key is not None:
                            _ME_CACHE.pop(me_cache_key, None)
                        raise RemoteSiteError('social_site_key_rejected')
                    if not 200 <= response.status_code < 300:
                        raise RemoteSiteError('social_site_unavailable')
                    body = bytearray()
                    async for part in response.aiter_bytes():
                        body.extend(part)
                        if len(body) > 1_000_000:
                            raise RemoteSiteError('social_response_too_large')
        except RemoteSiteError:
            raise
        except (httpx.HTTPError, TimeoutError, ValueError):
            raise RemoteSiteError('social_site_unavailable') from None
        try:
            result = json.loads(body)
        except (TypeError, ValueError):
            raise RemoteSiteError('social_response_invalid') from None
        if not isinstance(result, dict):
            raise RemoteSiteError('social_response_invalid')
        if me_cache_key is not None:
            if len(_ME_CACHE) > 256:
                _ME_CACHE.clear()
            _ME_CACHE[me_cache_key] = (time.monotonic(), dict(result))
        return result
