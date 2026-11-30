"""Bounded, read-only history lookup. Recalled summaries are not primary facts."""
from pathlib import Path
from . import books


async def recall(messages):
    if books.ROOT != Path(__file__).resolve().parents[1]:
        return []
    query = '\n'.join(m['text'] for m in messages[-8:])
    if not query.strip():
        return []
    from memory_v2.retrieval import search_records_when_ready
    # This background read ranks eight full source passages together.
    records = await search_records_when_ready(query, limit=8, warmup_timeout=180, search_timeout=180)
    return [{'id': item['id'], 'text': item['content'],
             'date': item['metadata']['source_date'],
             'source': 'recalled_summary_not_primary_statement'} for item in records]
