"""Shared topic/person recall lanes for social consumers, with no model gate."""
import asyncio


def format_recalled_memories(
    records,
    *,
    header="以下是本机记忆库召回的过去记录，不是当前外部发言。",
    empty_text="",
) -> str:
    """Format Memory V2 records cleanly without machine UUID/index metadata."""
    if not records:
        return empty_text
    lines = [header] if header else []
    for index, record in enumerate(records, 1):
        content = str(record.get("content") or "").strip()
        if not content:
            continue
        md = record.get("metadata") or {}
        d_from = str(md.get("source_date") or "").strip()
        d_to = str(md.get("latest_source_date") or "").strip()
        date_label = d_from if not d_to or d_to == d_from else f"{d_from}~{d_to}"
        subject = str(md.get("subject") or "").strip()
        if md.get("source_layer") == "legacy" or md.get("derived_legacy_summary"):
            layer = "旧资料印象"
        elif md.get("source_layer") == "cognition":
            layer = "认知归纳"
        else:
            layer = "历史记忆"
        meta = " · ".join(part for part in (date_label, subject, layer) if part)
        tag = f"[{index}] ({meta})" if meta else f"[{index}]"
        lines.append(f"{tag}\n{content}")
    if len(lines) <= (1 if header else 0):
        return empty_text
    return "\n\n".join(lines)


async def retrieve(query, bindings, known, search=None):
    from context_builder.context_settings import get_social_memory_recall_limit
    from memory_v2.retrieval import search_records

    limit = get_social_memory_recall_limit()
    if limit <= 0 or not str(query or "").strip():
        return [], 0, [query] if query else []
    search = search or search_records
    anchors = list(dict.fromkeys(b['entity_id'] for b in bindings if b['entity_id'] in known))
    queries = [query] + [known[sid]['name'] + ' ' + ' '.join(known[sid].get('aliases', [])) + '\n' + query
                         for sid in anchors]
    lanes = await asyncio.gather(*(search(q, limit=min(3, limit) if i == 0 else min(2, limit), max_record_chars=1200)
                                  for i, q in enumerate(queries)), return_exceptions=True)
    records, seen = [], set()
    for index in range(3):
        for lane in lanes:
            if isinstance(lane, BaseException) or index >= len(lane):
                continue
            record = lane[index]
            if record['id'] not in seen:
                seen.add(record['id'])
                records.append(record)
                if len(records) >= limit:
                    return records, sum(isinstance(l, BaseException) for l in lanes), queries
    return records[:limit], sum(isinstance(lane, BaseException) for lane in lanes), queries
