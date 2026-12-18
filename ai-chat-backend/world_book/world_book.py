"""
世界书 (World Book)
加载 Markdown+YAML 词条文件，按关键词触发，按需注入上下文。
与 SCP 百科不同：词条独立注入（不分组），最多 3 条。
"""

import os
import logging
from dataclasses import dataclass, field
from typing import List, Dict, Optional, Any

import frontmatter
from cognition.read_contract import directory_stamp, effective, ranked_candidates

logger = logging.getLogger(__name__)

MAX_ENTRIES_PER_INJECT = 3


@dataclass
class WorldBookEntry:
    filename: str
    name: str
    aliases: List[str] = field(default_factory=list)
    keywords: List[str] = field(default_factory=list)
    category: str = ""
    body: str = ""       # LLM 注入用（已剥离 "## 编辑记录" 审核元数据）
    body_full: str = ""  # 文件原文（含编辑记录，前端浏览页用）
    state: str = 'active'
    expires_at: str = ''


class WorldBook:
    """加载、索引、搜索世界书词条"""

    def __init__(self, entries_dir: Optional[str] = None, vector_embedder=None):
        if entries_dir is None:
            entries_dir = os.path.join(os.path.dirname(__file__), "entries")
        self.entries_dir = entries_dir
        self._entries: Dict[str, WorldBookEntry] = {}
        self._keyword_index: Dict[str, List[str]] = {}
        self._loaded = False
        self._vector_embedder = vector_embedder  # VectorEmbedder 实例（可选，用于语义检索）
        self._entry_embeddings: Dict[str, Any] = {}  # filename → embedding vector
        self._source_stamp = None

    def load_all(self) -> bool:
        if self._loaded:
            return len(self._entries) > 0

        self._entries.clear()
        self._keyword_index.clear()
        self._entry_embeddings.clear()
        if not os.path.isdir(self.entries_dir):
            logger.warning(f"世界书目录不存在: {self.entries_dir}")
            return False

        load_stamp = directory_stamp(self.entries_dir)

        for fname in sorted(os.listdir(self.entries_dir)):
            if not fname.endswith(".md"):
                continue
            fpath = os.path.join(self.entries_dir, fname)
            try:
                post = frontmatter.load(fpath)
            except Exception as e:
                logger.warning(f"世界书词条解析失败: {fname}: {e}")
                continue

            if not effective(post.get('cognition') or {}):
                continue
            name = post.get("name", "")
            if not name:
                continue

            keywords = post.get("keywords", [])
            if isinstance(keywords, str):
                keywords = [k.strip() for k in keywords.split(",") if k.strip()]
            keywords = [str(k).strip() for k in keywords if str(k).strip()]

            aliases = post.get("aliases", [])
            if isinstance(aliases, str):
                aliases = [a.strip() for a in aliases.split(",") if a.strip()]
            aliases = [str(a).strip() for a in aliases if str(a).strip()]

            # 注入用 body 剥离尾部 "## 编辑记录" 段（审核元数据，不进 LLM 上下文；文件本体不动）
            body_full = post.content.strip() if post.content else ""
            body = body_full
            if "## 编辑记录" in body:
                body = body.rsplit("## 编辑记录", 1)[0].strip()

            cognition = post.get('cognition')
            cognition = cognition if isinstance(cognition, dict) else {}
            entry = WorldBookEntry(
                filename=fname,
                name=name,
                aliases=aliases,
                keywords=keywords,
                category=post.get("category", ""),
                body=body,
                body_full=body_full,
                state=cognition.get('state', 'active'),
                expires_at=cognition.get('expires_at', ''),
            )
            self._entries[fname] = entry

            trigger_terms = set()
            trigger_terms.add(name.lower())
            for a in aliases:
                trigger_terms.add(a.lower())
            for k in keywords:
                trigger_terms.add(k.lower())

            for term in trigger_terms:
                term = term.strip()
                if not term:
                    continue
                if term not in self._keyword_index:
                    self._keyword_index[term] = []
                if fname not in self._keyword_index[term]:
                    self._keyword_index[term].append(fname)

        self._loaded = True
        self._source_stamp = load_stamp
        logger.info(f"世界书加载完成: {len(self._entries)} 个词条, {len(self._keyword_index)} 个关键词")

        # 预计算条目 embedding（语义检索用）
        if self._vector_embedder is not None:
            self._entry_embeddings.clear()
            for fname, entry in self._entries.items():
                embed_text = f"{entry.name} {' '.join(entry.aliases)} {' '.join(entry.keywords)} {entry.body[:500]}"
                try:
                    self._entry_embeddings[fname] = self._vector_embedder.embed_text(embed_text)
                except Exception as e:
                    logger.warning(f"世界书条目 embedding 失败: {entry.name}: {e}")
            logger.info(f"世界书 embedding 计算完成: {len(self._entry_embeddings)} 个条目")

        return len(self._entries) > 0

    def _semantic_search(self, query: str, top_k: int = 3) -> List[str]:
        """语义检索：返回相似度 > 0.6 的条目文件名列表"""
        if self._vector_embedder is None or not self._entry_embeddings:
            return []
        try:
            import numpy as np
            q_embed = self._vector_embedder.embed_text(query)
            scores = []
            for fname, emb in self._entry_embeddings.items():
                if not effective(self._entries[fname]):
                    continue
                sim = float(np.dot(q_embed, emb) / (np.linalg.norm(q_embed) * np.linalg.norm(emb) + 1e-8))
                if sim > 0.6:
                    scores.append((fname, sim))
            scores.sort(key=lambda x: -x[1])
            return [fname for fname, _ in scores[:top_k]]
        except Exception as e:
            logger.warning(f"世界书语义检索失败: {e}")
            return []

    def search(self, user_message: str, session_id: str = "") -> List[WorldBookEntry]:
        """词面与语义共同提名，最多返回 MAX_ENTRIES_PER_INJECT 条。
        session_id 参数保留用于 API 兼容，当前不再追踪冷却。"""
        self._ensure_current()
        if not self._loaded or not user_message:
            return []
        from cognition.entity_names import expand_query
        user_message = expand_query(user_message)
        msg_lower = user_message.lower()
        matched_fnames: Dict[str, int] = {}
        for keyword, fnames in self._keyword_index.items():
            if keyword in msg_lower:
                for fn in fnames:
                    matched_fnames[fn] = matched_fnames.get(fn, 0) + 1

        available = {fn for fn, entry in self._entries.items() if effective(entry)}
        selected = ranked_candidates(
            {fn: count for fn, count in matched_fnames.items() if fn in available},
            [fn for fn in self._semantic_search(user_message) if fn in available],
            limit=MAX_ENTRIES_PER_INJECT)
        return [self._entries[fn] for fn in selected]

    def _ensure_current(self):
        if not self._loaded or directory_stamp(self.entries_dir) != self._source_stamp:
            self.reload()

    def get_all_entries(self) -> List[WorldBookEntry]:
        self._ensure_current()
        return sorted((e for e in self._entries.values() if effective(e)), key=lambda e: e.name)

    def get_all_keywords(self) -> List[str]:
        self._ensure_current()
        return sorted(key for key, names in self._keyword_index.items()
                      if any(effective(self._entries[name]) for name in names))

    def reload(self) -> bool:
        self._loaded = False
        return self.load_all()

    def set_vector_embedder(self, embedder):
        """注入 VectorEmbedder 实例用于语义检索"""
        self._vector_embedder = embedder
        if self._loaded:
            self.reload()


_global_world_book: Optional[WorldBook] = None


def get_global_world_book() -> WorldBook:
    global _global_world_book
    if _global_world_book is None:
        _global_world_book = WorldBook()
        _global_world_book.load_all()
    return _global_world_book
