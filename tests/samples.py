import io

from PIL import Image


def make_image(fmt: str, width: int = 64, height: int = 48) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), "teal").save(buffer, fmt)
    return buffer.getvalue()


def make_jpeg(width: int, height: int) -> bytes:
    return make_image("JPEG", width, height)


def make_png(width: int, height: int) -> bytes:
    return make_image("PNG", width, height)
