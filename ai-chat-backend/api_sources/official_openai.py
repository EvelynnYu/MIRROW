"""Network and read-only access checks for the official endpoint only."""
import time
import uuid
from urllib.parse import urlsplit
from urllib.request import getproxies

import httpx


def _uses_system_proxy(hostname: str | None) -> bool:
    if not hostname:
        return False
    return (
        hostname in {
            'api.openai.com',
            'generativelanguage.googleapis.com',
            'aiplatform.googleapis.com',
            'oauth2.googleapis.com',
        }
        or hostname.endswith('-aiplatform.googleapis.com')
    )


def configured_proxy(url: str):
    if not _uses_system_proxy(urlsplit(str(url)).hostname):
        return None
    values = getproxies()
    return values.get('https') or values.get('all') or None


async def check_model(source):
    from . import audit
    from .availability import record_outcome
    station, model = source['station'], source['model']
    task_id = uuid.uuid4().hex
    started = time.monotonic()
    identity = {'station_id': station['id'], 'station_name': station['name'],
                'source_id': model['id'], 'model': model['model']}
    handle = audit.begin(task_id, 'test', 'connection_test', identity)
    status, error, code = 'error', '', 0
    try:
        async with httpx.AsyncClient(proxy=configured_proxy(station['base_url']), trust_env=False,
                                     timeout=httpx.Timeout(20, connect=10)) as client:
            response = await client.get('https://api.openai.com/v1/models',
                headers={'Authorization': 'Bearer ' + source['api_key']})
        code = response.status_code
        if code == 200:
            visible = any(row.get('id') == model['model'] for row in response.json().get('data', []))
            status, error = ('ok', '') if visible else ('error', 'model_not_visible')
        else:
            status = 'http_error'
            error = 'invalid_api_key' if code == 401 else 'access_denied' if code == 403 else 'provider_http_error'
    except httpx.TimeoutException:
        status, error = 'timeout', 'connection_timeout'
    except (httpx.HTTPError, ValueError, TypeError):
        status, error = 'connection_error', 'connection_failed'
    audit.finish(handle, status, error_code=error, http_status=code)
    record_outcome(source, status, http_status=code)
    return {'status': status, 'error_code': error, 'http_status': code,
            'duration_ms': round((time.monotonic()-started)*1000), 'task_id': task_id,
            'probe_kind': 'model_access', 'generation_tested': False}
