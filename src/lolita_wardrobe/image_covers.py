"""Prefer a clean original when the same photo is embedded in a shopping screenshot."""

from io import BytesIO
from functools import lru_cache

from PIL import Image, ImageChops, ImageOps, ImageStat


def _shopping_photo_bottom(image):
    """Recognize a full-width square photo above a bright, text-heavy phone page."""
    width, height = image.size
    if height < width * 1.85:
        return None
    gray = image.convert("L")
    pixels = gray.tobytes()
    rows = [pixels[y * width:(y + 1) * width] for y in range(height)]

    def fraction(row, threshold):
        return sum(value > threshold for value in row) / width
    tail = rows[round(height * .55):]
    if sum(fraction(row, 220) for row in tail) / len(tail) < .66:
        return None
    # Text rows combine dark strokes and long white spaces. Several such rows
    # distinguish listing information from empty studio backgrounds.
    if sum(min(row) < 195 and fraction(row, 220) > .55 for row in tail) < 5:
        return None
    for y in range(round(width * .91), round(width * 1.1)):
        if (all(fraction(row, 215) < .42 for row in rows[y-3:y-1]) and
                all(fraction(row, 225) > .68 for row in rows[y+1:y+3])):
            return min(y + 1, height) / height
    return None


def prefer_matching_originals(drafts, images):
    @lru_cache(maxsize=len(images))
    def thumbnail(index):
        with Image.open(BytesIO(images[index])) as source:
            image = ImageOps.exif_transpose(source)
            height = round(48 * image.height / image.width)
            if not 12 <= height <= 200:
                return None
            return image.convert("RGB").resize((48, height), Image.Resampling.LANCZOS)

    for draft in drafts:
        index = draft["photo_index"]
        sources = draft["source_indices"]
        if index is None:
            continue
        screen = thumbnail(index)
        if screen is None:
            continue
        best, distance = None, 8.0
        for candidate in sources:
            if candidate == index:
                continue
            photo = thumbnail(candidate)
            if photo is None or screen.height < photo.height + 16:
                continue
            # Ignore phone overlays at image edges. Uniform backgrounds supply
            # too little information for a reliable visual match.
            border = (5, 3, 43, photo.height - 3)
            middle = photo.crop(border)
            if max(ImageStat.Stat(middle).stddev) < 18:
                continue
            for top in range(screen.height - photo.height + 1):
                patch = screen.crop((5, top + 3, 43, top + photo.height - 3))
                error = sum(ImageStat.Stat(ImageChops.difference(middle, patch)).mean) / 3
                if error < distance:
                    best, distance = candidate, error
        if best is None and (draft["photo_kind"] == "original" or
                (draft["photo_box"] and draft["photo_box"][1] < .08 and draft["photo_box"][2] - draft["photo_box"][0] > .9)):
            bottom = _shopping_photo_bottom(screen)
            if bottom is not None:
                draft.update(photo_kind="screenshot", photo_box=[0, 0, 1, bottom])
        if best is not None:
            draft.update(photo_index=best, photo_kind="original", photo_box=[0, 0, 1, 1])
