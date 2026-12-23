"""Full-text embedding windows. Windows never become memory identities."""
from __future__ import annotations

import re


_FINE_PASSAGE_MIN_CHARS = 180
_FINE_PASSAGE_SALT = 'fine-v1\0'


def sentence_passage_windows(
    text: str,
    *,
    target_chars: int = 140,
    min_split_chars: int = _FINE_PASSAGE_MIN_CHARS,
    overlap_sentences: int = 1,
    max_passages: int = 24,
) -> tuple[str, ...]:
    """Split long summaries into sentence-aligned overlapping passages for focused semantic matching."""
    stripped = str(text or '').strip()
    if len(stripped) <= min_split_chars:
        return (text,)
    raw = [part.strip() for part in re.split(r'(?<=[。！？；;\n])', stripped) if part.strip()]
    if len(raw) <= 1:
        raw = [part.strip() for part in re.split(r'(?<=[，,])', stripped) if part.strip()]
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
        chunks = chunks[:max_passages]
    return tuple(chunks) if chunks else (text,)


class FullTextEmbedder:
    FINE_PASSAGE_MIN_CHARS = _FINE_PASSAGE_MIN_CHARS
    FINE_PASSAGE_SALT = _FINE_PASSAGE_SALT

    def __init__(self, embedder, query_instruction):
        self.embedder = embedder
        self.query_instruction = query_instruction

    def passage_digest_salt(self, text: str) -> str:
        return self.FINE_PASSAGE_SALT if len(str(text or '').strip()) > self.FINE_PASSAGE_MIN_CHARS else ''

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
        self.embedder._ensure_model_loaded()
        tokenizer = self.embedder.model.tokenizer
        limit = int(self.embedder.model.max_seq_length)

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
