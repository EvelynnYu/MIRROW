"""Opt-in artifact bridge to existing MIRROW host capabilities, never an open backdoor."""
from html.parser import HTMLParser
from .store import now

FAMILIES = frozenset(('愉悦', '亲近', '安定', '兴趣', '低落', '担忧', '恼怒', '排斥', '惊讶', '复杂/未归类'))
MAX_CAPABILITY_SCAN_BYTES = 256 * 1024


class _Capabilities(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tokens = set()

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == 'meta' and values.get('name') == 'mirrow-workshop-capabilities':
            self.tokens.update(token for token in values.get('content', '').split() if token)


def capabilities(path):
    if path.suffix.lower() not in ('.html', '.htm') or path.stat().st_size > MAX_CAPABILITY_SCAN_BYTES:
        return frozenset()
    parser = _Capabilities()
    parser.feed(path.read_text(encoding='utf-8'))
    return frozenset(parser.tokens)


def supports_mood(path):
    return 'mood.v1' in capabilities(path)


def supports_storage(path):
    return 'storage.v1' in capabilities(path)


def project_mood(affect):
    result = {'status': 'unavailable', 'family': None, 'checked_at': now()}
    try:
        settings = affect.settings()
        if settings.get('engine_mode') != 'enabled' or not settings.get('resonance_recognition_enabled') or not settings.get('resonance_channel_enabled'):
            return result
        dominant = (affect.get_projection().get('resonance') or {}).get('dominant') or {}
        if dominant.get('family') in FAMILIES:
            result.update(status='available', family=dominant['family'])
    except Exception:
        pass
    return result
