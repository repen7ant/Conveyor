import pytest

from conveyor.api.uploads.detect import declared_matches, detect_format
from tests.samples import make_image

HEIC_HEAD = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic"


@pytest.mark.parametrize(
    ("pillow_format", "expected"),
    [
        ("JPEG", "jpg"),
        ("PNG", "png"),
        ("WEBP", "webp"),
        ("GIF", "gif"),
        ("BMP", "bmp"),
        ("TIFF", "tiff"),
        ("AVIF", "avif"),
    ],
)
def test_detect_format(pillow_format: str, expected: str) -> None:
    assert detect_format(make_image(pillow_format)) == expected


def test_detect_heic() -> None:
    assert detect_format(HEIC_HEAD) == "heic"


@pytest.mark.parametrize(
    "head",
    [b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n", b"PK\x03\x04\x14\x00\x00\x00\x08\x00", b"hello\n"],
)
def test_detect_unsupported(head: bytes) -> None:
    assert detect_format(head) is None


@pytest.mark.parametrize(
    ("detected", "filename", "content_type", "expected"),
    [
        ("jpg", "a.JPEG", "image/jpeg", True),
        ("jpg", "a", None, True),
        ("jpg", "photo.jfif", "image/jpeg", True),
        ("png", "a.jpg", None, False),
        ("jpg", "a.exe", None, False),
        ("jpg", "a.jpg", "image/png", False),
        ("jpg", "a.jpg", "application/octet-stream", True),
    ],
)
def test_declared_matches(
    detected: str, filename: str | None, content_type: str | None, expected: bool
) -> None:
    assert declared_matches(detected, filename, content_type) is expected
