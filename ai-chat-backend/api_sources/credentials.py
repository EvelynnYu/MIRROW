"""Public credential readiness without confusing local login with API keys."""


def credential_state(station, environment):
    if station.get('protocol') == 'google-vertex':
        from .google_official import vertex_credential_state
        state = vertex_credential_state(environment)
        return {'credential_kind': 'google_vertex', 'credential_ready': bool(state['ready']), 'key_configured': bool(state['ready'])}
    ready = bool(environment.get(station.get('key_env'), '').strip())
    return {'credential_kind': 'api_key', 'credential_ready': ready, 'key_configured': ready}
