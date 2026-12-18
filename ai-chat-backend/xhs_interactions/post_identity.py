"""One equivalence contract for matching and claiming an observed post."""
import unicodedata
from .store import digest


def author_name(value):
    return unicodedata.normalize('NFKC',str(value)).strip()


def identity_fields(note):
    return [note['profile_id'],note['note_title'],note['note_body'].strip()]


def source_ref(note):
    return digest(['xhs-post-source-v1',*identity_fields(note)])


def target_identity(note):
    return digest(['xhs-native-post-v1',*identity_fields(note)])


def display_title(note, *, fallback='未显示独立标题的图文', max_len=32):
    """Return the native title, or a compact first-line body summary for title-less posts."""
    title = str((note or {}).get('note_title') or '').strip()
    if title:
        return title
    body = str((note or {}).get('note_body') or '')
    first_line = next((line.strip() for line in body.splitlines() if line.strip()), '')
    compact = ' '.join(first_line.split())
    if not compact:
        return fallback
    if len(compact) <= max_len:
        return compact
    return compact[:max_len].rstrip() + '…'


def card_matches_locator(card_title, locator):
    """Match a profile listing card title against a titled or title-less post locator."""
    expected_title = str((locator or {}).get('note_title') or '')
    if expected_title:
        return card_title == expected_title
    ct = ' '.join(str(card_title or '').split()).rstrip('.…')
    body = ' '.join(str((locator or {}).get('note_body') or '').split())
    return bool(body and (ct == '' or (len(ct) >= 4 and body.startswith(ct))))


def matches_locator(note,locator):
    return bool(note and note['note_title']==locator['note_title']
                and note['note_body'].strip()==locator['note_body'].strip()
                and author_name(note['note_author'])==author_name(locator['note_author']))
