"""Markdown remains authoritative; reads never migrate or mutate entries."""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
import tempfile
import threading
import unicodedata
from datetime import datetime

import frontmatter

ROOT = Path(__file__).resolve().parents[1]
LOCK = threading.RLock()
DOMAINS = {"self": "self_book", "other": "other_book", "world": "world_book"}
KINDS = {"fact", "self_reflection", "interpretation", "theory", "agreement", "preference"}
SUBJECTS = {"k": "AI", "human": "人类伙伴", "shared": "AI 与人类伙伴", "unknown": "未标注"}
MIRROR_FACT = "AI 与人类伙伴是两个独立主体；认知条目须区分认识的主体、对象与证据来源。"


class BookError(ValueError):
    pass


class RevisionConflict(BookError):
    pass


def subject_catalog():
    from .other_book import entities
    return {**SUBJECTS, **{k: v["name"] for k, v in entities().items()}}


def revision(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def strip_log(body: str) -> str:
    return body.split("## 编辑记录", 1)[0].strip()


def folder(domain: str) -> Path:
    if domain not in DOMAINS:
        raise BookError("未知认知领域")
    return ROOT / DOMAINS[domain] / "entries"


_ORIG_PATH_READ_TEXT = Path.read_text
_READ_CACHE_LOCK = threading.Lock()
_READ_CACHE: dict[tuple[str, str, str], tuple[int, int, dict]] = {}


def _copy_entry(entry: dict) -> dict:
    copied = dict(entry)
    for key in ("aliases", "keywords", "maintenance_links", "topics"):
        value = copied.get(key)
        if isinstance(value, list):
            copied[key] = list(value)
    return copied


def _read_cached_ref(path: Path, domain: str) -> dict:
    base = folder(domain).resolve()
    resolved = path.resolve()
    cache_key = (domain, str(resolved), str(base))
    can_cache = Path.read_text is _ORIG_PATH_READ_TEXT
    st = resolved.stat() if can_cache else None
    if st is not None:
        with _READ_CACHE_LOCK:
            cached = _READ_CACHE.get(cache_key)
            if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
                return cached[2]
    raw = resolved.read_text(encoding="utf-8")
    post = frontmatter.loads(raw)
    meta = post.get("cognition", {})
    meta = meta if isinstance(meta, dict) else {}
    name = str(post.get("name", path.stem))
    def terms(key):
        value = post.get(key, [])
        return [str(v) for v in value] if isinstance(value, list) else [str(value)]
    entry = {
        "name": name, "domain": domain, "body": strip_log(post.content), "body_full": post.content,
        "aliases": terms("aliases"), "keywords": terms("keywords"),
        "category": str(post.get("category", "")), "revision": revision(raw),
        "subject_id": meta.get("subject_id", "k" if domain == "self" else "unknown"),
        "knower_id": meta.get("knower_id", "k" if domain == "self" else "unknown"),
        "kind": meta.get("kind", "self_reflection" if domain == "self" else "interpretation" if domain == 'other' else "fact"),
        "core": meta.get("core") is True,
        "source": meta.get("source", "历史条目，来源未标注"),
        "updated_at": meta.get("updated_at", ""),
        "maintenance_links": post.get("cognition_updates", []),
        "owner_id": meta.get("owner_id", "k"), "scope": meta.get("scope", "person"),
        "basis": meta.get("basis", "inferred"), "state": meta.get("state", "active"),
        "expires_at": meta.get("expires_at", ""),
        "topics": meta.get("topics", []),
        "redirect_to": meta.get("redirect_to"),
        "entry_id": post.get("entry_id", revision(domain + ":" + resolved.relative_to(base).as_posix())[:24]),
    }
    if st is not None:
        with _READ_CACHE_LOCK:
            if len(_READ_CACHE) > 5000:
                _READ_CACHE.clear()
            _READ_CACHE[cache_key] = (st.st_mtime_ns, st.st_size, entry)
    return entry


def _read(path: Path, domain: str) -> dict:
    return _copy_entry(_read_cached_ref(path, domain))


def unread_meta(domain: str, *, include_merged=False) -> list[dict]:
    base = folder(domain)
    if not base.exists():
        return []
    resolved_base = base.resolve()
    result = []
    for path in sorted(base.rglob("*.md")):
        if not path.resolve().is_relative_to(resolved_base):
            continue
        entry = _read_cached_ref(path, domain)
        if include_merged or entry['state'] != 'merged':
            result.append({
                "domain": entry["domain"],
                "entry_id": entry["entry_id"],
                "revision": entry["revision"],
                "updated_at": entry["updated_at"],
            })
    return result


def catalog(domain: str, *, include_merged=False) -> list[dict]:
    base = folder(domain)
    if not base.exists():
        return []
    result = []
    for path in sorted(base.rglob("*.md")):
        if not path.resolve().is_relative_to(base.resolve()):
            continue
        entry = _read(path, domain)
        if include_merged or entry['state'] != 'merged':
            result.append(entry)
    return result


def locate(domain: str, name: str) -> Path:
    base = folder(domain)
    matches = []
    for path in base.rglob("*.md"):
        if path.resolve().is_relative_to(base.resolve()):
            entry = _read(path, domain)
            if entry["name"] == name:
                matches.append(path)
    if len(matches) != 1:
        raise BookError("词条不存在或名称不唯一，请重新选择")
    return matches[0]


def atomic_text(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".cognition-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def reload_domain(domain: str):
    # Avoid importing global application state in isolated tests.
    if ROOT != Path(__file__).resolve().parents[1]:
        return
    if domain == "self":
        from self_book import get_global_self_book
        get_global_self_book().reload()
    elif domain == "world":
        from world_book import get_global_world_book
        get_global_world_book().reload()
    elif domain == "other":
        from .other_retrieval import refresh
        refresh()


def receipt_present(domain: str, name: str, receipt: str) -> bool:
    try:
        path = locate(domain, name)
    except BookError:
        return False
    return receipt in frontmatter.load(path).get("cognition_receipts", [])


_RESERVED_WINDOWS_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10))}
)


def _is_windows_safe_stem(name: str) -> bool:
    return (
        bool(name)
        and not any(c in name for c in '\\/:*?"<>|')
        and name not in {".", ".."}
        and not name.endswith(".")
        and name.split(".")[0].upper() not in _RESERVED_WINDOWS_NAMES
    )


def _entry_filename(domain: str, name: str) -> Path:
    """Keep readable filenames when safe, decoupling display titles from OS limits."""
    base = folder(domain).resolve()
    if _is_windows_safe_stem(name):
        candidate = (base / f"{name}.md").resolve()
        if candidate.is_relative_to(base) and not candidate.exists():
            return candidate
    safe_stem = re.sub(r'[\\/:*?"<>|\s.]+', "_", name).strip("_")[:40]
    if not _is_windows_safe_stem(safe_stem):
        safe_stem = "entry"
    digest = revision(domain + ":" + name)[:10]
    candidate = (base / f"{safe_stem}_{digest}.md").resolve()
    counter = 2
    while candidate.exists():
        candidate = (base / f"{safe_stem}_{digest}_{counter}.md").resolve()
        counter += 1
    if not candidate.is_relative_to(base):
        raise BookError("词条路径无效")
    return candidate


def validate_name(name):
    if isinstance(name, str) and any(ord(char) < 32 for char in name):
        raise BookError("词条名不能包含换行或控制字符")
    if not isinstance(name, str) or not name.strip() or name != name.strip() or len(name) > 100:
        raise BookError("词条名无效")


def title_key(name: str) -> str:
    """Formatting-only lookup key, never proof of semantic entity equality."""
    return ''.join(unicodedata.normalize('NFKC', name).casefold().split())


def save(domain: str, name: str, data: dict, *, receipt: str = "", editor: str = "", provenance: dict | None = None,
         notify: bool = True, before_write=None) -> dict:
    """CAS revision + local recoverable snapshot; preserve all unrelated YAML."""
    with LOCK:
        create = data.get("revision") == "new"
        if receipt and receipt_present(domain, name, receipt):
            return _read(locate(domain, name), domain)
        if create:
            validate_name(name)
            if any(e["name"] == name or (domain == 'world' and title_key(e['name']) == title_key(name)) for e in catalog(domain)):
                raise RevisionConflict("词条已存在，请刷新后编辑")
            path = _entry_filename(domain, name)
            raw, post = "", frontmatter.Post("", name=name)
        else:
            path = locate(domain, name)
            raw = path.read_text(encoding="utf-8")
            post = frontmatter.loads(raw)
            if isinstance(post.get('cognition'), dict) and post['cognition'].get('state') == 'merged':
                raise BookError('该旧页已归并，请修改其现行目标，原文仍可核对')
            if receipt and receipt in post.get("cognition_receipts", []):
                return _read(path, domain)
            if data.get("revision") != revision(raw):
                raise RevisionConflict("词条已变化，请刷新并重新预览，未覆盖新内容")
        title = data.get("name", name)
        validate_name(title)
        if title != name:
            if create:
                raise BookError("新建标题与请求不一致")
            if any((title_key(e['name']) == title_key(title) if domain == 'world' else e['name'].casefold() == title.casefold()) and e['name'] != name for e in catalog(domain)):
                raise RevisionConflict("同名词条已存在，请使用其他标题")
            # Keep physical identity and receipts stable: one atomic file write,
            # not a create/delete pair. Display title is Markdown frontmatter.
            post["name"] = title
        content = str(data.get("body", "")).strip()
        if not content:
            raise BookError("正文不能为空")
        old_cognition = post.get("cognition", {})
        old_cognition = old_cognition if isinstance(old_cognition, dict) else {}
        subject = data.get("subject_id", old_cognition.get("subject_id", "k" if domain == "self" else "unknown"))
        kind = data.get("kind", old_cognition.get("kind", "self_reflection" if domain == "self" else "interpretation" if domain == 'other' else "fact"))
        if subject not in subject_catalog() or kind not in KINDS:
            raise BookError("认知归属无效")
        knower = "k" if domain == "self" else data.get("knower_id", old_cognition.get("knower_id", "unknown"))
        if knower not in subject_catalog():
            raise BookError("观点归属无效")
        if "core" in data and not isinstance(data["core"], bool):
            raise BookError("核心标记无效")
        if domain == "self" and subject != "k":
            raise BookError("自我书主体是 助手；他人的事实请保存到世界书")
        if domain == "world" and kind in {"self_reflection", "theory"}:
            raise BookError("自我认识请保存到自我书")
        for key in ("aliases", "keywords"):
            value = data.get(key, post.get(key, []))
            if not isinstance(value, list) or any(not isinstance(v, str) for v in value):
                raise BookError("别名与关键词需要文本列表")
            post[key] = list(dict.fromkeys(v.strip() for v in value if v.strip()))
        if domain == "self" and "category" in data:
            category = data["category"]
            if not isinstance(category, str):
                raise BookError("自我书分类需要文本")
            if category.strip():
                post["category"] = category.strip()
        if title != name and name != "镜影":
            post['aliases'] = list(dict.fromkeys([*post['aliases'], name]))
        if "镜影" in post.get("aliases", []) and subject in {"k", "human"}:
            raise BookError("镜影是双方的相对关系，不能作为某一方固定别名")
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        old_id = str(post.get("entry_id") or "")
        post["entry_id"] = old_id if re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", old_id) else revision(domain + ":" + path.relative_to(folder(domain)).as_posix())[:24]
        previous = post.get("cognition", {})
        previous = previous if isinstance(previous, dict) else {}
        other_metadata = {}
        if domain == "other":
            from .other_book import metadata
            other_metadata = metadata(data, previous, subject, knower)
        from .topics import normalize as normalize_topics, carry_annotations
        topic_input = data.get('topics') if 'topics' in data else carry_annotations(
            previous.get('topics', []), strip_log(post.content), strip_log(content))
        topics = normalize_topics(topic_input, strip_log(content))
        editor = editor or ("本地手动确认" if not receipt else "本地审核建议")
        post["cognition"] = {**previous, **other_metadata, "subject_id": subject, "knower_id": knower, "kind": kind,
                             "core": data.get("core", previous.get("core", False)) if domain in {"self", "other", "world"} else False,
                             "source": previous.get("source") or editor,
                             "last_edited_by": editor, "updated_at": stamp, "topics": topics}
        if receipt:
            post["cognition_receipts"] = list(dict.fromkeys([*post.get("cognition_receipts", []), receipt]))
        if provenance:
            updates = post.get("cognition_updates", [])
            if not isinstance(updates, list):
                raise BookError("维护来源记录损坏，未覆盖")
            post["cognition_updates"] = [*updates, provenance]
        old_log = post.content.split("## 编辑记录", 1)[1].strip() if "## 编辑记录" in post.content else ""
        post.content = strip_log(content) + f"\n\n## 编辑记录\n- {stamp}: {editor}\n" + old_log
        if raw:
            backup = ROOT / "data" / "cognition_backups" / domain / post["entry_id"] / (revision(raw) + ".md")
            if not backup.exists():
                atomic_text(backup, raw)
        serialized = frontmatter.dumps(post) + "\n"
        if before_write is not None:
            before_write(path, serialized)
        atomic_text(path, serialized)
        with _READ_CACHE_LOCK:
            _READ_CACHE.pop((domain, str(path.resolve()), str(folder(domain).resolve())), None)
        if notify and domain in {'self', 'other', 'world'}:
            from .brief import invalidate
            invalidate()
        if notify:
            reload_domain(domain)
        return _read(path, domain)


def related_entries(name: str, keywords: list, body: str = "", domain: str = "world") -> list[dict]:
    """Candidates only: category overlap never establishes entity equality."""
    result = []
    proposed = {str(name).strip().casefold(), *(str(k).strip().casefold() for k in keywords)} - {""}
    for entry in catalog(domain):
        identities = {entry["name"].casefold(), *(a.casefold() for a in entry["aliases"])}
        direct = sorted(proposed & identities)
        if domain == 'world' and title_key(name) == title_key(entry['name']):
            direct = direct or [entry['name']]
        mentioned = sorted(t for t in identities if len(t) >= 2 and t in body.casefold())
        overlap = sorted(proposed & {k.casefold() for k in entry["keywords"]})
        if direct or mentioned or overlap:
            result.append({"name": entry["name"], "reason": "名称或别名匹配" if direct else "正文提及已有实体" if mentioned else "关键词相关，需确认主体",
                           "terms": direct or mentioned or overlap})
    return result


def core_context(interlocutor_ids=None, default_interlocutors=None) -> str:
    from .read_contract import effective
    from .other_book import resolve_interlocutors
    subjects = {'k', *resolve_interlocutors(interlocutor_ids, default_interlocutors)}
    if 'human' in subjects:
        subjects.add('shared')
    parts = ["主体与关系事实：" + MIRROR_FACT]
    for entry in catalog("self"):
        if entry["core"] and entry['subject_id'] == 'k' and effective(entry):
            parts.append(f"核心自我记录：{entry['name']}（来源：{entry['source']}）\n{entry['body']}")
    for entry in catalog('world'):
        if entry['core'] and entry['subject_id'] in subjects and effective(entry):
            parts.append(f"已留存的基础认识：{entry['name']}（来源：{entry['source']}）\n{entry['body']}")
    return "\n\n".join(parts)


def person_projection(subject: str) -> list[dict]:
    return [e for e in catalog("world") if e["subject_id"] == subject]
