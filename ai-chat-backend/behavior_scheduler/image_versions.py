"""Read the previously retained version of a local historical attachment."""

def retained_picture(extra):
    return next((v for v in reversed(extra.get("previous_images") or [])
                 if v.get("attachment_status") == "ready" and v.get("image_url")), None)
