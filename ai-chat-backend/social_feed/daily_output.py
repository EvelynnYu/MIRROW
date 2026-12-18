"""Keep a returned daily decision until its unchanged input can be committed."""
import hashlib
import json
import os
from pathlib import Path
import tempfile


async def returned_output(store, target_date, prompt, call, validate):
    identity = hashlib.sha256((target_date + '\n' + prompt).encode('utf-8')).hexdigest()
    folder = Path(store.db_path).with_suffix('.daily-outputs')
    path = folder / (identity + '.json')
    # An updated parser may accept a return previously archived for diagnosis.
    # Reuse only the same day's exact prompt. Ordinary semantic failures retain
    # the explicit retry path below.
    for checkpoint in [path] if path.exists() else sorted(folder.glob(identity + '-*.invalid.json')):
        saved = json.loads(checkpoint.read_text('utf-8'))
        raw = saved['raw']
        if (saved['identity'] != identity or saved['target_date'] != target_date or not isinstance(raw, str)
                or saved['raw_digest'] != hashlib.sha256(raw.encode('utf-8')).hexdigest()):
            raise ValueError('daily_social_output_checkpoint_invalid')
        try:
            validate(raw)
        except (ValueError, RuntimeError):
            if checkpoint == path:
                raise
            continue
        return raw
    raw = await call(prompt)
    if not isinstance(raw, str):
        raise ValueError('daily_social_output_not_text')
    value = {'identity': identity, 'target_date': target_date, 'raw': raw,
             'raw_digest': hashlib.sha256(raw.encode('utf-8')).hexdigest()}
    invalid = None
    try:
        validate(raw)
    except ValueError as exc:
        invalid = exc
    except RuntimeError as exc:
        invalid = exc
    if invalid is not None:
        # Preserve diagnostics without making an invalid return the reusable
        # decision. A later explicit retry retains the pre-checkpoint behavior.
        path = folder / (identity + '-' + value['raw_digest'] + '.invalid.json')
    folder.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=folder, prefix='.output-', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    if invalid is not None:
        raise invalid
    return raw


def verify_material(original, current, before_sources, current_sources, active_topics):
    if active_topics:
        raise RuntimeError('daily_social_active_topics')
    if current is None:
        raise RuntimeError('daily_social_diary_missing')
    if current.id != original.id or current.content != original.content:
        raise RuntimeError('daily_social_diary_changed')
    if current_sources != before_sources:
        changed = [key for key in ('messages', 'body_digest')
                   if current_sources.get(key) != before_sources.get(key)]
        raise RuntimeError('daily_social_sources_changed:' + ','.join(changed))
