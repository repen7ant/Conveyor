import io
import os
import shutil
import time
from pathlib import Path

import pytest
from PIL import Image

from conveyor.core.formats import TYPES
from conveyor.workers import image
from conveyor.workers.image import build_command, convert_image
from conveyor.workers.runner import BadInputError, ConversionTimeout
from tests.samples import make_jpeg

needs_magick = pytest.mark.skipif(
    shutil.which("magick") is None, reason="ImageMagick 7 is not installed"
)


def fake_magick(tmp_path: Path, body: str) -> str:
    path = tmp_path / "magick"
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return str(path)


def test_command_resize() -> None:
    assert build_command(Path("/w/in"), "jpg", Path("/w/out"), "webp", 1280) == [
        "magick",
        "JPEG:/w/in[0]",
        "-auto-orient",
        "-strip",
        "-resize",
        "1280x>",
        "-resize",
        "24000000@>",
        "WEBP:/w/out",
    ]


def test_command_area_limit() -> None:
    assert build_command(Path("/w/in"), "png", Path("/w/out"), "avif", None) == [
        "magick",
        "PNG:/w/in[0]",
        "-auto-orient",
        "-strip",
        "-resize",
        "12000000@>",
        "AVIF:/w/out",
    ]


def test_command_jpg_white_background() -> None:
    assert build_command(Path("/w/in"), "png", Path("/w/out"), "jpg", None) == [
        "magick",
        "PNG:/w/in[0]",
        "-auto-orient",
        "-strip",
        "-background",
        "white",
        "-alpha",
        "remove",
        "-alpha",
        "off",
        "JPEG:/w/out",
    ]


def test_command_pdf() -> None:
    assert build_command(Path("/w/in"), "gif", Path("/w/out"), "pdf", None) == [
        "magick",
        "GIF:/w/in",
        "-auto-orient",
        "-strip",
        "PDF:/w/out",
    ]


async def test_convert_bad_input(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(image, "MAGICK", fake_magick(tmp_path, "echo 'bad header' >&2\nexit 1\n"))

    with pytest.raises(BadInputError):
        await convert_image(tmp_path / "in", "jpg", tmp_path / "out", "webp", {}, 5)


async def test_convert_killed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(image, "MAGICK", fake_magick(tmp_path, "kill -9 $$\n"))

    with pytest.raises(RuntimeError, match="signal 9"):
        await convert_image(tmp_path / "in", "jpg", tmp_path / "out", "webp", {}, 5)


async def test_convert_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pid_file = tmp_path / "pid"
    monkeypatch.setattr(
        image, "MAGICK", fake_magick(tmp_path, f"echo $$ > {pid_file}\nexec sleep 5\n")
    )
    started = time.monotonic()

    with pytest.raises(ConversionTimeout):
        await convert_image(tmp_path / "in", "jpg", tmp_path / "out", "webp", {}, 0.5)

    assert time.monotonic() - started < 3
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)


@needs_magick
@pytest.mark.parametrize(("width", "size"), [(1280, (1280, 960)), (4000, (2000, 1500))])
async def test_convert_real(tmp_path: Path, width: int, size: tuple[int, int]) -> None:
    src, dst = tmp_path / "in", tmp_path / "out"
    src.write_bytes(make_jpeg(2000, 1500, exif_gps=True))

    await convert_image(src, "jpg", dst, "webp", {"width": width}, 30)

    with Image.open(io.BytesIO(dst.read_bytes())) as result:
        assert result.format == "WEBP"
        assert result.size == size
        assert not result.getexif()


@needs_magick
async def test_convert_transparent_to_jpg(tmp_path: Path) -> None:
    src, dst = tmp_path / "in", tmp_path / "out"
    buffer = io.BytesIO()
    Image.new("RGBA", (64, 48), (0, 0, 0, 0)).save(buffer, "PNG")
    src.write_bytes(buffer.getvalue())

    await convert_image(src, "png", dst, "jpg", {}, 30)

    with Image.open(io.BytesIO(dst.read_bytes())) as result:
        assert result.convert("RGB").getpixel((0, 0)) == (255, 255, 255)


@needs_magick
async def test_convert_area_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(TYPES["image"].max_pixels, "webp", 10_000)
    src, dst = tmp_path / "in", tmp_path / "out"
    src.write_bytes(make_jpeg(400, 100))

    await convert_image(src, "jpg", dst, "webp", {}, 30)

    with Image.open(io.BytesIO(dst.read_bytes())) as result:
        assert result.size == (200, 50)
