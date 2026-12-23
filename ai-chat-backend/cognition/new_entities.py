"""Validation for new other-book entities proposed during daily digestion."""
from __future__ import annotations

from . import books, entity_names, other_book

_RAW_GENERIC_TERMS = (
    '老婆', '老公', '宝宝', '宝贝', '亲爱的', '爱人', '伴侣', '对象',
    '朋友', '好朋友', '闺蜜', '死党', '同事', '同学', '室友', '邻居',
    '老板', '领导', '老师', '医生', '网友', '陌生人', '路人', '群友',
    '有人', '那个人', '对方', '人家', '家人',
    '爸', '妈', '爸爸', '妈妈', '母亲', '父亲',
    '哥哥', '姐姐', '弟弟', '妹妹', '儿子', '女儿',
)
GENERIC_CONFLICT_TERMS = frozenset(entity_names.normalize(term) for term in _RAW_GENERIC_TERMS)


def validate_new_entity(raw, known) -> dict:
    """Validate a read-only new-entity proposal without registering or modifying aliases."""
    if not isinstance(raw, dict) or set(raw) - {'name', 'type', 'aliases'}:
        raise books.BookError('新人物格式无效，仅支持 name、type 和可选 aliases')
    raw_name = raw.get('name')
    if not isinstance(raw_name, str):
        raise books.BookError('请提供新人物名称 name')
    clean_name = other_book.validate_entity_name(raw_name)
    if len(clean_name) > 40:
        raise books.BookError('新人物名称最多 40 字')
    if entity_names.normalize(clean_name) in GENERIC_CONFLICT_TERMS:
        raise books.BookError('新人物主名不能直接使用通用或亲密称呼（如“老婆”“朋友”），请改用可区分的名称')
    entity_type = raw.get('type')
    if entity_type not in {'human', 'silicon', 'other'}:
        raise books.BookError('新人物类型需为 human、silicon 或 other')
    aliases = raw.get('aliases', [])
    if aliases is None:
        aliases = []
    if not isinstance(aliases, list) or any(not isinstance(alias, str) for alias in aliases):
        raise books.BookError('新人物别名需为字符串列表')
    for alias in aliases:
        clean_alias = alias.strip()
        if clean_alias and entity_names.normalize(clean_alias) in GENERIC_CONFLICT_TERMS:
            raise books.BookError('新人物别名不能直接使用通用或亲密称呼')
    matched = entity_names.resolve_name(clean_name, known)
    if matched in {'human', 'k'}:
        raise books.BookError('不能为人类伙伴或 AI 新建他者实体')
    if matched is not None:
        return {
            'existing_subject_id': matched,
            'name': known[matched]['name'],
            'type': known[matched].get('type', 'other'),
            'aliases': [],
        }
    clean_aliases = entity_names.validate_aliases(clean_name, aliases, known)
    return {
        'existing_subject_id': None,
        'name': clean_name,
        'type': entity_type,
        'aliases': clean_aliases,
    }
