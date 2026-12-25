"""助手-owned understanding of other entities. Names never establish identity."""
import json
import uuid
import re
from datetime import datetime

from . import books

SCOPES = {"person": "长期人物认识", "relationship": "助手 与对方的关系"}
BASES = {"self_report": "对方自述", "observed": "助手 的观察", "inferred": "助手 的理解／推断", "mutual_agreement": "双方明确共识"}


def entities():
    result = {"human": {"id": "human", "name": "人类伙伴", "type": "human"}}
    path = books.ROOT / "data" / "other_book_entities.json"
    if path.exists():
        extra = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(extra, dict) and 'human' in extra:
            labels = extra.pop('human')
            if (not isinstance(labels, dict) or set(labels) != {'aliases', 'preferred_name'}
                    or not isinstance(labels['aliases'], list) or not all(isinstance(n, str) for n in labels['aliases'])
                    or labels['preferred_name'] not in ['', result['human']['name'], *labels['aliases']]):
                raise books.BookError("人类伙伴的称呼登记格式有误，请核对实体登记")
            result['human'].update(labels)
        if not isinstance(extra, dict) or any(k in books.SUBJECTS for k in extra):
            raise books.BookError("实体登记损坏，未使用不确定身份")
        result.update(extra)
    return result



_CREDENTIAL_PATTERNS = (
    ("private_key", re.compile(r"-----BEGIN\s+(?:[A-Z0-9]+\s+)?PRIVATE KEY-----", re.IGNORECASE)),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{20,}\b", re.IGNORECASE)),
    ("api_token", re.compile(r"\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b")),
    ("secret_assignment", re.compile(
        r"(?:\b(?:password|passwd|pwd|secret|token|api[ _-]?key|access[ _-]?key)\b"
        r"|密码|密钥|令牌|访问令牌)\s*[:=：]\s*[\"']?[^\s\"',;]{12,}",
        re.IGNORECASE,
    )),
)


def _detect_credential_category(text: str):
    import unicodedata
    if not isinstance(text, str):
        return None
    normalized = unicodedata.normalize("NFKC", text)
    for category, pattern in _CREDENTIAL_PATTERNS:
        if pattern.search(normalized):
            return category
    return None


def validate_entity_name(name):
    """Validate an other-book entity name against reservation and safety rules."""
    if not isinstance(name, str):
        raise books.BookError("请使用实体名称；助手 是认知主体，镜影不是固定实体名")
    clean = name.strip()
    if (
        not clean
        or clean.casefold() in {"k", "ai", "助手", "镜影", "k和用户", "k与用户", "双方", "我们的关系", "k 与用户"}
        or re.search(r"(?:K|AI|助手|用户|人类伙伴)\s*(?:和|与|及|&).*(?:K|AI|助手|用户|人类伙伴)", clean, re.I)
    ):
        raise books.BookError("请使用实体名称；助手 是认知主体，镜影不是固定实体名")
    if len(clean) > 64 or len(clean.splitlines()) != 1 or any(ord(c) < 32 for c in clean):
        raise books.BookError("实体名称需为 1 至 64 字的单行有效文字")
    if _detect_credential_category(clean):
        raise books.BookError("实体名称无效：请填写不含凭据的称呼")
    return clean


def register(name, entity_type, aliases=None):
    clean = validate_entity_name(name)
    if entity_type not in {"human", "silicon", "other"}:
        raise books.BookError("实体类型无效")
    aliases = aliases or []
    if not isinstance(aliases, list) or any(not isinstance(alias, str) for alias in aliases):
        raise books.BookError("实体别名无效")
    with books.LOCK:
        from .entity_names import resolve_name, validate_aliases
        known = entities()
        if resolve_name(clean, known):
            raise books.BookError("名称已登记，请选择已有实体；不同实体请使用可区分的名称")
        aliases = validate_aliases(clean, aliases, known)
        path = books.ROOT / "data" / "other_book_entities.json"
        extra = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        rid = "entity_" + uuid.uuid4().hex[:16]
        extra[rid] = {"id": rid, "name": clean, "type": entity_type, "aliases": list(dict.fromkeys(a.strip() for a in aliases if a.strip() and a.strip() != '镜影'))}
        books.atomic_text(path, json.dumps(extra, ensure_ascii=False, indent=2))
        return extra[rid]


def metadata(data, previous, subject, knower):
    if subject not in entities() or knower != "k" or data.get("owner_id", "k") != "k":
        raise books.BookError("他者书归属于 助手，描述对象必须是已登记的其他实体")
    scope = data.get("scope", previous.get("scope", "person"))
    basis = data.get("basis", previous.get("basis", "inferred"))
    state = data.get("state", previous.get("state", "active"))
    expires = data.get("expires_at", previous.get("expires_at", "")) or ""
    if scope not in SCOPES or basis not in BASES or state not in {"active", "inactive"}:
        raise books.BookError("人物／关系范围、认识依据或生效状态无效")
    if expires:
        try:
            datetime.fromisoformat(expires)
        except (TypeError, ValueError):
            raise books.BookError("有效期格式无效") from None
    if data.get("kind", previous.get("kind", "interpretation")) not in {"preference", "interpretation", "agreement"}:
        raise books.BookError("具体事实属于世界书；他者书保存长期认识、偏好与关系约定")
    return {"owner_id": "k", "scope": scope, "basis": basis, "state": state, "expires_at": expires}


def effective(entry):
    from .read_contract import effective as current
    return current(entry)


def resolve_interlocutors(interlocutor_ids=None, default_interlocutors=None):
    selected = default_interlocutors if interlocutor_ids is None else interlocutor_ids
    selected = ["human"] if selected is None else selected
    if not isinstance(selected, (list, tuple)) or any(not isinstance(x, str) for x in selected):
        raise books.BookError("交互对象必须使用实体编号列表")
    known = entities()
    return list(dict.fromkeys(x for x in selected if x in known))


def context(*, core=False, interlocutor_ids=None, default_interlocutors=None, user_message="", context_query="", memories=None, inspection=None):
    selected = resolve_interlocutors(interlocutor_ids, default_interlocutors)
    names = entities()
    from .other_retrieval import selected_entries
    # Entity admission is based on the current utterance and the actual
    # interlocutor only.  Recalled event text may mention many people; letting
    # it pick cognition subjects made unrelated profiles leak into private chat.
    query = str(context_query or user_message or "")
    retrieved = selected_entries(query, selected, expand_entities=False) if not core else None
    if retrieved is not None:
        selected = list(dict.fromkeys([*selected, *(e["subject_id"] for e in retrieved)]))
    parts = []
    if inspection is not None:
        inspection.update({'selected_entities': selected, 'core_only': bool(core), 'entities': []})
    from .entity_names import shared_name_peers
    for sid in selected:
        entity = names[sid]
        shared = shared_name_peers(sid, names)
        if entity.get('aliases') or entity.get('preferred_name') or shared:
            aliases = [str(alias).strip() for alias in entity.get('aliases', []) if str(alias).strip()]
            preferred = str(entity.get('preferred_name', '') or '').strip()
            naming = [f"已登记称呼：{entity['name']}"]
            if preferred and preferred != entity['name']:
                naming.append(f"常用称呼：{preferred}")
            if aliases:
                naming.append(f"其他称呼：{'、'.join(aliases)}")
            if shared:
                naming.append('同名提示：' + '；'.join(f'「{term}」同时也是 {"、".join(peers)} 的称呼' for term, peers in shared))
            parts.append('；'.join(naming))
        items = [e for e in (retrieved if retrieved is not None else books.catalog("other")) if e["subject_id"] == sid and e["core"] == core and effective(e)]
        items.sort(key=lambda e: (-sum(bool(t) and t.casefold() in query for t in [e["name"], *e["keywords"]]), e["name"]))
        canonical = [e for e in items if e["name"] == names[sid]["name"]]
        # Dynamic details keep the ranked matches even when a canonical entry
        # exists. Core identity retains its existing canonical projection.
        chosen = (canonical or items) if core else items[:3]
        if inspection is not None:
            inspection['entities'].append({'entity_id': sid, 'eligible_entries': len(items), 'selected_entries': len(chosen), 'has_naming_metadata': bool(entity.get('aliases') or entity.get('preferred_name') or shared)})
        for e in chosen:
            from .other_facets import project
            from . import other_retrieval
            cached = other_retrieval._facet_vectors.get(e['name'])
            vectors = cached[1] if cached and cached[0] == e['revision'] else None
            body = project(e, '' if core else query, other_retrieval._embedder, vectors)
            parts.append(f"助手 对 {names[sid]['name']} 的主观认识：{body}")
    return "\n\n".join(parts)
