"""Spec IMG-1..IMG-5: photo input validation, orientation, metadata and warnings."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from tests.conftest import image_bytes
from vigil.vision.image_input import ImageInputError, prepare_image


def decode(data: bytes) -> Image.Image:
    return Image.open(io.BytesIO(data))


# --------------------------------------------------------------------------- #
# IMG-1: format validation by decoded content
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(("fmt", "mode"), [("JPEG", "RGB"), ("PNG", "RGB"), ("WEBP", "RGB")])
def test_supported_formats_are_normalised_to_jpeg(fmt: str, mode: str) -> None:
    prepared = prepare_image(image_bytes((640, 480), fmt=fmt, mode=mode), min_side=480)
    assert prepared.width == 640
    assert prepared.height == 480
    assert prepared.source_format == fmt
    assert prepared.data[:2] == b"\xff\xd8"  # JPEG SOI
    decoded = decode(prepared.data)
    assert decoded.format == "JPEG"
    assert decoded.size == (640, 480)
    assert prepared.warnings == ()


def test_corrupt_bytes_are_rejected_with_a_helpful_message() -> None:
    with pytest.raises(ImageInputError) as excinfo:
        prepare_image(b"this is definitely not an image")
    assert "readable image" in str(excinfo.value)
    assert "JPEG" in str(excinfo.value)


def test_unsupported_format_is_rejected_by_content_not_extension() -> None:
    gif = image_bytes((640, 480), fmt="GIF")
    with pytest.raises(ImageInputError) as excinfo:
        prepare_image(gif)
    assert "GIF" in str(excinfo.value)
    assert "JPEG, PNG, or WebP" in str(excinfo.value)


def test_empty_upload_is_rejected() -> None:
    with pytest.raises(ImageInputError, match="no image"):
        prepare_image(b"")


# --------------------------------------------------------------------------- #
# IMG-2: orientation and metadata
# --------------------------------------------------------------------------- #
def test_exif_orientation_is_applied() -> None:
    # Left half red, right half blue, 120x80. EXIF orientation 6 means the
    # displayed image is rotated 90 degrees clockwise: 80x120, red on top.
    image = Image.new("RGB", (120, 80), (0, 0, 255))
    for x in range(60):
        for y in range(80):
            image.putpixel((x, y), (255, 0, 0))
    exif = Image.Exif()
    exif[274] = 6
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=95, exif=exif)

    prepared = prepare_image(buffer.getvalue(), min_side=10)

    assert prepared.width == 80
    assert prepared.height == 120
    assert prepared.exif_orientation_applied is True
    decoded = decode(prepared.data)
    assert decoded.size == (80, 120)
    top = decoded.getpixel((40, 10))
    bottom = decoded.getpixel((40, 110))
    assert top[0] > 200 and top[2] < 60
    assert bottom[2] > 200 and bottom[0] < 60


def test_metadata_is_stripped() -> None:
    exif = Image.Exif()
    exif[315] = "Secret Photographer"  # Artist
    original = image_bytes((640, 480), fmt="JPEG", exif=exif)
    assert b"Secret Photographer" in original

    prepared = prepare_image(original, min_side=480)
    assert b"Secret Photographer" not in prepared.data
    decoded = decode(prepared.data)
    assert decoded.getexif().get(315) is None
    assert prepared.exif_orientation_applied is False


def test_transparent_png_is_flattened_to_rgb() -> None:
    image = Image.new("RGBA", (640, 480), (255, 0, 0, 0))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    prepared = prepare_image(buffer.getvalue(), min_side=480)
    decoded = decode(prepared.data)
    assert decoded.mode == "RGB"
    assert decoded.getpixel((10, 10)) == (255, 255, 255)


# --------------------------------------------------------------------------- #
# IMG-3: pixel budget
# --------------------------------------------------------------------------- #
def test_pixel_limit_is_enforced() -> None:
    large = image_bytes((500, 500), fmt="PNG")
    with pytest.raises(ImageInputError) as excinfo:
        prepare_image(large, max_pixels=100_000)
    message = str(excinfo.value)
    assert "too large" in message
    assert "limit" in message
    assert excinfo.value.code == "too_many_pixels"


# --------------------------------------------------------------------------- #
# IMG-5: low-resolution warning
# --------------------------------------------------------------------------- #
def test_low_resolution_warns() -> None:
    prepared = prepare_image(image_bytes((300, 200)), min_side=480)
    assert prepared.width == 300
    assert prepared.height == 200
    assert len(prepared.warnings) == 1
    assert "300x200" in prepared.warnings[0]
    assert "resolution" in prepared.warnings[0].lower()


def test_warning_threshold_is_exclusive_below_min_side() -> None:
    assert prepare_image(image_bytes((480, 480)), min_side=480).warnings == ()
    assert prepare_image(image_bytes((479, 480)), min_side=480).warnings
