"""Official GPT main-chat request options; preserve the assembled materials."""
from urllib.parse import urlsplit


def apply_main_options(payload: dict, base_url: str) -> None:
    if (urlsplit(base_url).hostname != 'api.openai.com'
            or payload.get('model') != 'gpt-5.6-sol'):
        return
    # Reasoning and the visible answer share this output allowance.  Standard
    # processing and low effort keep an interactive conversation economical.
    limit = payload.pop('max_tokens', None)
    payload['max_completion_tokens'] = max(8192, limit or 0)
    for key in ('temperature', 'top_p', 'top_logprobs'):
        payload.pop(key, None)
    payload.update(reasoning_effort='low', service_tier='default', store=False)
