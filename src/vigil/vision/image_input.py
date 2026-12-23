"""Validate and normalise user-uploaded photos before inference.

Everything here happens in memory. Photos from phones are frequently rotated
with EXIF orientation, carry GPS/device metadata, or are far larger than the
detector needs; this module fixes all three and enforces a pixel budget before
Pillow allocates the full image.
"""

from __future__ import annotations

import io
from dataclasses import dataclass

from PIL import Image, ImageOps

ALLOWED_FORMATS = frozenset({"JPEG", "PNG", "WEBP"})
# Pillow reports multi-picture JPEGs from some phone cameras as MPO.
_FORMAT_ALIASES = {"MPO": "JPEG"}
_EXIF_ORIENTATION_TAG = 0x0112
_JPEG_QUALITY = 92


class ImageInputError(ValueError):
    """User-facing photo validation error with a stable machine code."""

    def __init__(self, message: str, *, code: str = "invalid_image") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class PreparedImage:
    """Normalised image bytes plus quality metadata for the API response."""

    data: bytes
    width: int
    height: int
    source_format: str
    source_bytes: int
    exif_orientation_applied: bool
    warnings: tuple[str, ...]


def prepare_image(
    payload: bytes,
    *,
    max_pixels: int = 25_000_000,
    min_side: int = 480,
) -> PreparedImage:
    """Decode, orient, flatten and re-encode an upload as metadata-free JPEG."""
    if not payload:
        raise ImageInputError(
            "no image data received; choose a JPEG, PNG, or WebP photo",
            code="empty_image",
        )

    try:
        with Image.open(io.BytesIO(payload)) as raw:
            detected = (raw.format or "").upper()
            source_format = _FORMAT_ALIASES.get(detected, detected)
            if source_format not in ALLOWED_FORMATS:
                raise ImageInputError(
                    f"unsupported image format {source_format or 'unknown'}; "
                    "use JPEG, PNG, or WebP",
                    code="unsupported_format",
                )

            width, height = raw.size
            if width <= 0 or height <= 0:
                raise ImageInputError("image has no pixels", code="invalid_image")
            if width * height > max_pixels:
                limit_mp = max_pixels / 1_000_000
                actual_mp = (width * height) / 1_000_000
                raise ImageInputError(
                    f"image is too large ({width}x{height}, {actual_mp:.1f} MP); "
                    f"the limit is {limit_mp:g} MP. Resize the photo and try again.",
                    code="too_many_pixels",
                )

            try:
                orientation = raw.getexif().get(_EXIF_ORIENTATION_TAG, 1)
            except Exception:  # malformed EXIF should not block a usable image
                orientation = 1

            oriented = ImageOps.exif_transpose(raw)
            rgb = _to_rgb(oriented)
            buffer = io.BytesIO()
            # Re-encoding drops EXIF/GPS/device metadata and guarantees a
            # format OpenCV can decode regardless of what the client sent.
            rgb.save(buffer, format="JPEG", quality=_JPEG_QUALITY)
            data = buffer.getvalue()
    except ImageInputError:
        raise
    except Image.DecompressionBombError as exc:
        raise ImageInputError(
            "image dimensions are too large to process safely; resize it and try again",
            code="too_many_pixels",
        ) from exc
    except Exception as exc:  # Pillow raises several types for corrupt files
        raise ImageInputError(
            "file is not a readable image; choose a JPEG, PNG, or WebP photo",
            code="unreadable_image",
        ) from exc

    warnings: list[str] = []
    if min(rgb.width, rgb.height) < min_side:
        warnings.append(
            f"Low resolution image ({rgb.width}x{rgb.height}); small or distant workers may be "
            f"missed. Use a photo at least {min_side} px on the short side for best results."
        )

    return PreparedImage(
        data=data,
        width=rgb.width,
        height=rgb.height,
        source_format=source_format,
        source_bytes=len(payload),
        exif_orientation_applied=orientation not in (None, 1),
        warnings=tuple(warnings),
    )


def _to_rgb(image: Image.Image) -> Image.Image:
    if image.mode == "RGB":
        return image.copy()
    if image.mode in {"RGBA", "LA"} or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return image.convert("RGB")
