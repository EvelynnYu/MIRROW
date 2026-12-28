"""Full-text embedding windows. Windows never become memory identities."""
from __future__ import annotations

import re
from typing import Sequence


_FINE_PASSAGE_MIN_CHARS = 180
_FINE_PASSAGE_SALT = 'fine-v1\0'
_FULL_COVERAGE_PASSAGE_SALT = 'fine-v2-fullcov\0'
PASSAGE_WINDOW_VERSION = 'full-text-v2'


def _raw_sentence_units(stripped: str) -> list[str]:
    raw = [part.strip() for part in re.split(r'(?<=[。！？；;\n])', stripped) if part.strip()]
    if len(raw) <= 1:
        raw = [part.strip() for part in re.split(r'(?<=[，,])', stripped) if part.strip()]
    return raw


def _merge_raw_sentences_balanced(raw: Sequence[str], target_groups: int) -> list[str]:
    """Partition raw sentences contiguously into at most target_groups balanced non-empty strings."""
    n = len(raw)
    if n == 0:
        return []
    k = max(1, min(int(target_groups), n))
    if k == n:
        return list(raw)
    groups: list[str] = []
    pos = 0
    remaining_chars = sum(len(s) for s in raw)
    for g in range(k):
        groups_left = k - g
        if groups_left == 1:
            groups.append(''.join(raw[pos:]))
            break
        target = remaining_chars / groups_left
        cur = raw[pos]
        pos += 1
        while (n - pos) > (groups_left - 1):
            nxt = raw[pos]
            if len(cur) >= target:
                break
            if abs((len(cur) + len(nxt)) - target) > abs(len(cur) - target):
                break
            cur += nxt
            pos += 1
        remaining_chars -= len(cur)
        groups.append(cur)
    return groups


def sentence_passage_windows(
    text: str,
    *,
    target_chars: int = 140,
    min_split_chars: int = _FINE_PASSAGE_MIN_CHARS,
    overlap_sentences: int = 1,
    max_passages: int = 24,
) -> tuple[str, ...]:
    """Split long summaries into sentence-aligned overlapping passages without losing tail sentences."""
    stripped = str(text or '').strip()
    if len(stripped) <= min_split_chars:
        return (text,)
    raw = _raw_sentence_units(stripped)
    if len(raw) <= 1:
        return (text,)
    chunks: list[str] = []
    if len(stripped) <= 450:
        chunks.append(stripped)
    i = 0
    while i < len(raw):
        chunk = raw[i]
        j = i + 1
        while j < len(raw) and len(chunk) + len(raw[j]) <= target_chars + 30:
            chunk += raw[j]
            j += 1
        if chunk not in chunks:
            chunks.append(chunk)
        if j >= len(raw):
            break
        i = max(i + 1, j - overlap_sentences) if (j - i) >= 2 else j
    if max_passages > 0 and len(chunks) > max_passages:
        if len(stripped) <= 450 and chunks and chunks[0] == stripped and max_passages >= 2:
            merged = [stripped, *_merge_raw_sentences_balanced(raw, max_passages - 1)]
        else:
            merged = _merge_raw_sentences_balanced(raw, max_passages)
        deduped: list[str] = []
        seen: set[str] = set()
        for piece in merged:
            if piece and piece not in seen:
                seen.add(piece)
                deduped.append(piece)
        chunks = deduped
    return tuple(chunks) if chunks else (text,)


def passage_coverage_stats(
    text: str,
    *,
    target_chars: int = 140,
    min_split_chars: int = _FINE_PASSAGE_MIN_CHARS,
    overlap_sentences: int = 1,
    max_passages: int = 24,
) -> dict[str, object]:
    """Report sentence coverage ratio of emitted windows for diagnostics and benchmarks."""
    stripped = str(text or '').strip()
    raw = _raw_sentence_units(stripped) if len(stripped) > min_split_chars else ([stripped] if stripped else [])
    if len(raw) <= 1:
        passages = sentence_passage_windows(
            text, target_chars=target_chars, min_split_chars=min_split_chars,
            overlap_sentences=overlap_sentences, max_passages=max_passages,
        )
        return {
            'raw_sentence_count': len(raw),
            'emitted_passages': len(passages),
            'covered_sentences': len(raw),
            'coverage_ratio': 1.0,
            'used_balanced_merge': False,
        }
    unbounded = sentence_passage_windows(
        text, target_chars=target_chars, min_split_chars=min_split_chars,
        overlap_sentences=overlap_sentences, max_passages=0,
    )
    passages = sentence_passage_windows(
        text, target_chars=target_chars, min_split_chars=min_split_chars,
        overlap_sentences=overlap_sentences, max_passages=max_passages,
    )
    covered = sum(1 for unit in raw if any(unit in passage for passage in passages))
    return {
        'raw_sentence_count': len(raw),
        'emitted_passages': len(passages),
        'covered_sentences': covered,
        'coverage_ratio': covered / len(raw),
        'used_balanced_merge': bool(max_passages > 0 and len(unbounded) > max_passages),
    }


class FullTextEmbedder:
    FINE_PASSAGE_MIN_CHARS = _FINE_PASSAGE_MIN_CHARS
    FINE_PASSAGE_SALT = _FINE_PASSAGE_SALT
    FULL_COVERAGE_PASSAGE_SALT = _FULL_COVERAGE_PASSAGE_SALT
    PASSAGE_WINDOW_VERSION = PASSAGE_WINDOW_VERSION

    def __init__(self, embedder, query_instruction):
        self.embedder = embedder
        self.query_instruction = query_instruction

    def passage_digest_salt(self, text: str) -> str:
        stripped = str(text or '').strip()
        if len(stripped) <= self.FINE_PASSAGE_MIN_CHARS:
            return ''
        if len(sentence_passage_windows(stripped, min_split_chars=self.FINE_PASSAGE_MIN_CHARS, max_passages=0)) > 24:
            return self.FULL_COVERAGE_PASSAGE_SALT
        return self.FINE_PASSAGE_SALT

    def passage_windows(self, text: str, *, prefix: str = '', query: bool = False) -> tuple[str, ...]:
        if query:
            return self.windows(text, prefix=prefix)
        self.embedder._ensure_model_loaded()
        if int(self.embedder.model.max_seq_length) < 128:
            return self.windows(text, prefix=prefix)
        pieces = sentence_passage_windows(text, min_split_chars=self.FINE_PASSAGE_MIN_CHARS)
        deduped: list[str] = []
        seen: set[str] = set()
        for piece in pieces:
            for win in self.windows(piece, prefix=prefix):
                if win not in seen:
                    seen.add(win)
                    deduped.append(win)
        return tuple(deduped) if deduped else self.windows(text, prefix=prefix)

    def windows(self, text, *, prefix=''):
        import logging

        self.embedder._ensure_model_loaded()
        tokenizer = self.embedder.model.tokenizer
        limit = int(self.embedder.model.max_seq_length)
        hf_logger = logging.getLogger('transformers.tokenization_utils_base')
        old_level = hf_logger.level
        if old_level == logging.NOTSET or old_level < logging.ERROR:
            hf_logger.setLevel(logging.ERROR)
        try:
            return self._compute_windows(text, prefix, tokenizer, limit)
        finally:
            hf_logger.setLevel(old_level)

    def _compute_windows(self, text, prefix, tokenizer, limit):
        def fits(value):
            return len(tokenizer.encode(prefix + value, add_special_tokens=True,
                                         truncation=False)) <= limit

        if fits(text):
            return (text,)
        offsets = tokenizer(text, add_special_tokens=False, truncation=False,
                            return_offsets_mapping=True)['offset_mapping']
        budget = limit - len(tokenizer.encode(prefix, add_special_tokens=True)) - 4
        if budget < 1:
            raise ValueError('embedding_query_instruction_exceeds_window')
        cuts = [offsets[i][0] for i in range(budget, len(offsets), budget)] + [len(text)]
        pieces, start = [], 0
        for end in cuts:
            if end <= start:
                continue
            # Retokenizing a substring can change boundary tokens. Account for
            # the actual encoded substring rather than trusting character size.
            while not fits(text[start:end]):
                low, high = start + 1, end - 1
                while low < high:
                    mid = (low + high + 1) // 2
                    if fits(text[start:mid]):
                        low = mid
                    else:
                        high = mid - 1
                if not fits(text[start:low]):
                    raise ValueError('embedding_character_exceeds_window')
                pieces.append(text[start:low])
                start = low
            pieces.append(text[start:end])
            start = end
        return tuple(pieces)

    def embed_passages(self, texts, batch_size=32, *, query=False):
        import numpy as np
        prefix = self.query_instruction if query else ''
        windows = [self.passage_windows(text, prefix=prefix, query=query) for text in texts]
        flat = [prefix + part for parts in windows for part in parts]
        vectors = self.embedder.embed_texts(flat, batch_size=batch_size)
        output, start = [], 0
        for parts in windows:
            output.append(np.asarray(vectors[start:start + len(parts)]))
            start += len(parts)
        return output

    def embed_query_passages(self, text):
        return self.embed_passages([text], query=True)[0]
