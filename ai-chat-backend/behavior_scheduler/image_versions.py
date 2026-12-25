"""Read the previously retained version of a local historical attachment."""
import hashlib
import json


def retained_picture(extra):
    return next((v for v in reversed(extra.get("previous_images") or [])
                 if v.get("attachment_status") == "ready" and v.get("image_url")), None)


def legacy_key(call):
    # Only an unnumbered historical receipt needs a read-time identity.
    raw = json.dumps(call, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(raw).hexdigest()


def legacy_receipt_keys(calls):
    """Identify unnumbered slots. Identical receipts also bind to their positions."""
    slots = {}
    image_index = 0
    for index, call in enumerate(calls):
        if not isinstance(call, dict) or call.get("tool") != "generate_image":
            continue
        if not call.get("event_id") and not (call.get("extra_data") or {}).get("generation_id"):
            slots.setdefault(legacy_key(call), []).append((index, image_index))
        image_index += 1
    keys = {}
    for digest, positions in slots.items():
        if len(positions) == 1:
            keys[positions[0][0]] = digest
        else:
            layout = ",".join(str(pos) for _, pos in positions)
            for index, pos in positions:
                keys[index] = f"{digest}:{layout}:{pos}"
    return keys
