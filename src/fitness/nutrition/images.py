"""Meal photos are normalised before anything else touches them: decoded (so only real
images get stored), rotated upright, stripped of metadata (EXIF can hold a location),
downscaled and re-encoded as JPEG."""

import io
from dataclasses import dataclass

from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener

from fitness.errors import DomainError

MAX_UPLOAD_BYTES = 12 * 1024 * 1024
MAX_IMAGES = 4
MAX_EDGE_PX = 1280  # plenty for recognising food; keeps requests to the model small
_FORMATS = {"JPEG", "PNG", "WEBP", "HEIF"}  # HEIF: what iPhones save (.heic)

register_heif_opener()

Image.MAX_IMAGE_PIXELS = 60_000_000  # refuse decompression bombs


@dataclass
class NormalizedImage:
    data: bytes
    width: int
    height: int
    content_type: str = "image/jpeg"


def normalize(raw: bytes) -> NormalizedImage:
    if len(raw) > MAX_UPLOAD_BYTES:
        raise DomainError(f"an image may be at most {MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
    try:
        with Image.open(io.BytesIO(raw)) as image:
            if image.format not in _FORMATS:
                raise DomainError("images must be JPEG, PNG, WebP or HEIC")
            image = ImageOps.exif_transpose(image).convert("RGB")
            image.thumbnail((MAX_EDGE_PX, MAX_EDGE_PX))
            out = io.BytesIO()
            image.save(out, format="JPEG", quality=85)
            return NormalizedImage(out.getvalue(), image.width, image.height)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, ValueError) as e:
        raise DomainError("that file could not be read as an image") from e


def shrink(data: bytes, max_bytes: int, max_edge: int = 1024) -> bytes:
    """A smaller copy for sending to a model, at most `max_bytes`."""
    with Image.open(io.BytesIO(data)) as image:
        image = image.convert("RGB")
        for edge, quality in ((max_edge, 80), (max_edge, 60), (768, 60), (512, 50)):
            copy = image.copy()
            copy.thumbnail((edge, edge))
            out = io.BytesIO()
            copy.save(out, format="JPEG", quality=quality)
            if out.tell() <= max_bytes:
                break
        return out.getvalue()
