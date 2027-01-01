"""Product photos: checked, turned upright, shrunk, and stored as WebP in the public media storage."""

from __future__ import annotations

import logging
import re
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from io import BytesIO
from typing import IO

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from PIL import Image, ImageFile, ImageOps, UnidentifiedImageError
from rest_framework.exceptions import ValidationError

logger = logging.getLogger(__name__)

MAX_SIDE = 1200
MAX_PIXELS = 50_000_000  # Refuse small files that unpack into enormous pictures
_OWN_FILE = re.compile(r"(products/[0-9a-f]{32}\.webp)$")


_pillow_setting = threading.Lock()


@contextmanager
def _refuse_cut_off_files() -> Iterator[None]:
    """
    WeasyPrint makes Pillow accept half-received pictures for the whole process once a PDF
    has been made. Switch that off while reading a photo, then put it back.
    """
    with _pillow_setting:
        before = ImageFile.LOAD_TRUNCATED_IMAGES
        ImageFile.LOAD_TRUNCATED_IMAGES = False
        try:
            yield
        finally:
            ImageFile.LOAD_TRUNCATED_IMAGES = before


def _to_webp(upload: IO[bytes]) -> bytes:
    try:
        with _refuse_cut_off_files(), Image.open(upload, formats=["JPEG", "PNG", "WEBP"]) as img:
            if img.width * img.height > MAX_PIXELS:
                raise ValidationError({"photo": ["This photo is too large. Use a smaller one."]})
            img.draft("RGB", (MAX_SIDE * 2, MAX_SIDE * 2))
            upright = ImageOps.exif_transpose(img)
            upright.thumbnail((MAX_SIDE, MAX_SIDE))
            rgba = upright.convert("RGBA")
            # Saving a fresh image leaves out the camera's hidden data, such as GPS location
            flat = Image.new("RGB", rgba.size, "white")
            flat.paste(rgba, mask=rgba.getchannel("A"))
            out = BytesIO()
            flat.save(out, "WEBP", quality=82)
            return out.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError, ValueError) as exc:
        raise ValidationError({"photo": ["Use a JPEG, PNG or WebP photo."]}) from exc


def store_product_photo(upload) -> str:
    """Store the photo under a name never used before and return its URL."""
    if upload.size > settings.MAX_IMAGE_UPLOAD_BYTES:
        raise ValidationError({"photo": ["The photo must be 5 MB or smaller."]})
    content = ContentFile(_to_webp(upload))
    name = default_storage.save(f"products/{uuid.uuid4().hex}.webp", content)
    return default_storage.url(name)


def delete_stored_photo(url: str) -> None:
    """Delete a photo we stored. Links to pictures elsewhere are left alone."""
    match = _OWN_FILE.search(url)
    if not match or not url.endswith(default_storage.url(match[1])):
        return
    try:
        default_storage.delete(match[1])
    except Exception:
        # The product is already correct; a leftover file is harmless
        logger.exception("Could not delete old product photo")
